import math
import unicodedata
from collections import Counter
from itertools import combinations

from fastapi import FastAPI
from pydantic import BaseModel, Field

app = FastAPI(title="Business Logic Service", version="0.1.0")


# ---------- Costanti di dominio ----------

# Ingredienti che consideriamo sempre disponibili in casa
BASICS = {"ice", "water", "salt", "sugar"}

# Freschi e guarnizioni: costo trascurabile, NON consumano il budget di bottiglie
FRESH = {
    "lime", "lime juice", "lime peel", "lemon", "lemon juice", "lemon peel",
    "orange", "orange peel", "mint", "basil", "cucumber", "ginger",
    "egg", "egg white", "egg yolk", "cherry", "cherries", "maraschino cherry",
    "olive", "olives", "strawberries", "blackberries", "blueberries",
    "raspberries", "apple", "banana", "kiwi", "peach", "pear", "grapes",
    "milk", "cream", "half-and-half", "sugar syrup", "simple syrup",
}

# Parole chiave per stimare il profilo di gusto di una ricetta
BITTER_WORDS = ["campari", "aperol", "bitters", "vermouth", "amaro", "fernet",
                "cynar", "tonic", "grapefruit", "absinthe", "chartreuse", "suze"]
FRESH_WORDS = ["lime", "lemon", "mint", "cucumber", "soda", "tonic",
               "ginger beer", "ginger ale", "grapefruit", "basil", "orange juice"]
SWEET_WORDS = ["syrup", "grenadine", "liqueur", "triple sec", "amaretto", "kahlua",
               "cream", "cola", "pineapple", "cranberry", "orange juice", "honey",
               "schnapps", "curacao", "baileys", "cordial", "peach", "cherry",
               "coconut", "sugar", "apricot", "creme de", "maraschino", "galliano"]
SPIRITS = {"vodka", "gin", "rum", "whiskey", "whisky", "bourbon", "scotch",
           "tequila", "mezcal", "brandy", "cognac", "rye", "absinthe", "pisco",
           "cachaca", "grappa"}

TASTES = {"bitter", "fresh", "sweet", "strong", "low-sugar"}

DRINKS_PER_GUEST = 2.5
MAX_CANDIDATE_BOTTLES = 20  # limita l'esplosione combinatoria
DIVERSITY_WEIGHT = 0.5      # quanto pesa la somiglianza con i cocktail già scelti


# ---------- Utility ----------


def normalize(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name)
    no_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(no_accents.casefold().split())

def taste_profile(keys: list[str], sugar_data: dict[str, float] | None = None) -> dict[str, float]:
    """Stima il gusto di una ricetta, ogni valore tra 0 e 1."""

    def hits(words: list[str]) -> int:
        return sum(1 for k in keys if any(w in k for w in words))

    spirits = sum(1 for k in keys if any(t in SPIRITS for t in k.split()))
    sweet = min(1.0, hits(SWEET_WORDS) / 2)
    if sugar_data:  # dati reali (grammi di zucchero per ingrediente), se disponibili
        sweet = min(1.0, sum(sugar_data.get(k, 0.0) for k in keys) / 30)

    return {
        "bitter": min(1.0, float(hits(BITTER_WORDS))),
        "fresh": min(1.0, hits(FRESH_WORDS) / 2),
        "sweet": sweet,
        "strong": min(1.0, spirits / 2),
        "low-sugar": 1.0 - sweet,
    }

def similarity(a: frozenset, b: frozenset) -> float:
    """Somiglianza di Jaccard tra due insiemi di ingredienti: 0 = diversi, 1 = identici."""
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def pick_menu(makeable: list[dict], size: int) -> list[dict]:
    """Sceglie `size` cocktail bilanciando punteggio e varietà (selezione greedy)."""
    pool = sorted(makeable, key=lambda o: (-o["score"], o["name"]))
    menu: list[dict] = []
    while pool and len(menu) < size:
        best = max(
            pool,
            key=lambda o: o["score"]
            - DIVERSITY_WEIGHT * max((similarity(o["keys"], m["keys"]) for m in menu), default=0.0),
        )
        menu.append(best)
        pool.remove(best)
    return menu


# ---------- Modelli ----------

class Ingredient(BaseModel):
    name: str
    key: str


class Recipe(BaseModel):
    id: str
    name: str
    ingredients: list[Ingredient]


class SuggestRequest(BaseModel):
    inventory: list[str]
    recipes: list[Recipe]


class PartyRequest(BaseModel):
    guests: int = Field(ge=1, le=200)
    max_bottles: int = Field(default=2, ge=0, le=4)
    inventory: list[str]
    preferences: list[str] = []
    recipes: list[Recipe]
    sugar_data: dict[str, float] | None = None  # opzionale: per futuro Open Food Facts


# ---------- Endpoint ----------

@app.get("/health")
def health():
    return {"service": "logic", "status": "ok"}


@app.post("/suggest")
def suggest(req: SuggestRequest):
    owned = {normalize(n) for n in req.inventory} | BASICS

    ready, one_missing = [], []
    unlocks = Counter()   # chiave ingrediente -> quanti cocktail sblocca
    display = {}          # chiave ingrediente -> nome da mostrare

    for recipe in req.recipes:
        if not recipe.ingredients:
            continue
        missing = [i for i in recipe.ingredients if i.key not in owned]

        if not missing:
            ready.append({"id": recipe.id, "name": recipe.name})
        elif len(missing) == 1:
            item = missing[0]
            one_missing.append({"id": recipe.id, "name": recipe.name, "missing": item.name})
            unlocks[item.key] += 1
            display[item.key] = item.name

    shopping_tips = [
        {"ingredient": display[key], "unlocks": count}
        for key, count in sorted(unlocks.items(), key=lambda kv: (-kv[1], display[kv[0]]))
    ]

    return {
        "ready": sorted(ready, key=lambda r: r["name"]),
        "one_missing": sorted(one_missing, key=lambda r: r["name"]),
        "shopping_tips": shopping_tips,
    }


@app.post("/party")
def party(req: PartyRequest):
    owned = {normalize(n) for n in req.inventory} | BASICS
    prefs = [p for p in req.preferences if p in TASTES]

    total_drinks = math.ceil(req.guests * DRINKS_PER_GUEST)
    menu_size = min(total_drinks, max(3, min(6, math.ceil(req.guests / 2))))

    # 1. Per ogni ricetta: bottiglie da comprare, freschi da comprare, punteggio
    names: dict[str, str] = {}
    options = []
    for recipe in req.recipes:
        if not recipe.ingredients:
            continue
        for ing in recipe.ingredients:
            names[ing.key] = ing.name

        missing = [i.key for i in recipe.ingredients if i.key not in owned]
        bottles = frozenset(k for k in missing if k not in FRESH)
        fresh = frozenset(k for k in missing if k in FRESH)
        if len(bottles) > req.max_bottles:
            continue  # impossibile anche usando tutto il budget

        profile = taste_profile([i.key for i in recipe.ingredients], req.sugar_data)
        score = sum(profile[p] for p in prefs) / len(prefs) if prefs else 0.5
        options.append({"id": recipe.id, "name": recipe.name,
                        "bottles": bottles, "fresh": fresh, "score": score,
                        "keys": frozenset(i.key for i in recipe.ingredients) - BASICS})

    # 2. Bottiglie candidate: solo quelle che compaiono in ricette realizzabili
    counts = Counter(b for o in options for b in o["bottles"])
    candidates = [k for k, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    candidates = candidates[:MAX_CANDIDATE_BOTTLES]

        # 3. Ottimizzazione: scelgo le bottiglie provando tutte le combinazioni, dalla più piccola
    best_total, best_combo = -1.0, set()
    for size in range(0, min(req.max_bottles, len(candidates)) + 1):
        for combo in combinations(candidates, size):
            chosen = set(combo)
            makeable = [o for o in options if o["bottles"] <= chosen]
            top = sorted(makeable, key=lambda o: (-o["score"], o["name"]))[:menu_size]
            total = sum(o["score"] for o in top)
            if total > best_total + 1e-9:  # strettamente migliore: a parità vince il budget minore
                best_total, best_combo = total, chosen

    # Con le bottiglie scelte, compongo il menu finale privilegiando la varietà
    best_menu = pick_menu([o for o in options if o["bottles"] <= best_combo], menu_size)

    # 4. Porzioni e liste della spesa
    menu_out = []
    if best_menu:
        base, extra = divmod(total_drinks, len(best_menu))
        for idx, o in enumerate(best_menu):
            menu_out.append({
                "id": o["id"],
                "name": o["name"],
                "servings": base + (1 if idx < extra else 0),
                "score": round(o["score"], 2),
                "bottles_to_buy": sorted(names[k] for k in o["bottles"]),
                "fresh_to_buy": sorted(names[k] for k in o["fresh"]),
            })

    return {
        "guests": req.guests,
        "total_drinks": total_drinks,
        "preferences_used": prefs,
        "bottles_to_buy": sorted({names[k] for o in best_menu for k in o["bottles"]}),
        "fresh_to_buy": sorted({names[k] for o in best_menu for k in o["fresh"]}),
        "menu": menu_out,
    }