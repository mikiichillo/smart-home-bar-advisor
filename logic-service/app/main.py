import math
import unicodedata
from collections import Counter
from itertools import combinations

from fastapi import FastAPI
from pydantic import BaseModel, Field

app = FastAPI(title="Business Logic Service", version="0.1.0")


# ---------- Domain Constants ----------

# Ingredients considered always available at home
BASICS = {"ice", "water", "salt", "sugar"}

# Fresh items and garnishes: negligible cost, DO NOT consume the bottle budget
FRESH = {
    "lime", "lime juice", "lime peel", "lemon", "lemon juice", "lemon peel",
    "orange", "orange peel", "mint", "basil", "cucumber", "ginger",
    "egg", "egg white", "egg yolk", "cherry", "cherries", "maraschino cherry",
    "olive", "olives", "strawberries", "blackberries", "blueberries",
    "raspberries", "apple", "banana", "kiwi", "peach", "pear", "grapes",
    "milk", "cream", "half-and-half", "sugar syrup", "simple syrup",
}

# Keywords used to estimate the taste profile of a recipe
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
MAX_CANDIDATE_BOTTLES = 20  # limits combinatorial explosion
DIVERSITY_WEIGHT = 0.5      # weight of similarity to already selected cocktails


# ---------- Utilities ----------


def normalize(name: str) -> str:
    decomposed = unicodedata.normalize("NFKD", name)
    no_accents = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(no_accents.casefold().split())

def taste_profile(keys: list[str], sugar_data: dict[str, float] | None = None) -> dict[str, float]:
    """Estimates the taste of a recipe, with each value between 0 and 1."""

    def hits(words: list[str]) -> int:
        return sum(1 for k in keys if any(w in k for w in words))

    spirits = sum(1 for k in keys if any(t in SPIRITS for t in k.split()))
    sweet = min(1.0, hits(SWEET_WORDS) / 2)
    if sugar_data:  # actual data (grams of sugar per ingredient), if available
        sweet = min(1.0, sum(sugar_data.get(k, 0.0) for k in keys) / 30)

    return {
        "bitter": min(1.0, float(hits(BITTER_WORDS))),
        "fresh": min(1.0, hits(FRESH_WORDS) / 2),
        "sweet": sweet,
        "strong": min(1.0, spirits / 2),
        "low-sugar": 1.0 - sweet,
    }

def similarity(a: frozenset, b: frozenset) -> float:
    """Jaccard similarity between two sets of ingredients: 0 = completely different, 1 = identical."""
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def pick_menu(makeable: list[dict], size: int) -> list[dict]:
    """Selects `size` cocktails balancing score and variety (greedy selection)."""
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


# ---------- Models ----------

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
    sugar_data: dict[str, float] | None = None  # optional: for future Open Food Facts integration


# ---------- Endpoints ----------

@app.get("/health")
def health():
    return {"service": "logic", "status": "ok"}


@app.post("/suggest")
def suggest(req: SuggestRequest):
    owned = {normalize(n) for n in req.inventory} | BASICS

    ready, one_missing = [], []
    unlocks = Counter()   # ingredient key -> how many cocktails it unlocks
    display = {}          # ingredient key -> display name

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

    # 1. For each recipe: bottles to buy, fresh items to buy, score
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
            continue  # impossible even using the entire budget

        profile = taste_profile([i.key for i in recipe.ingredients], req.sugar_data)
        score = sum(profile[p] for p in prefs) / len(prefs) if prefs else 0.5
        options.append({"id": recipe.id, "name": recipe.name,
                        "bottles": bottles, "fresh": fresh, "score": score,
                        "keys": frozenset(i.key for i in recipe.ingredients) - BASICS})

    # 2. Candidate bottles: only those appearing in makeable recipes
    counts = Counter(b for o in options for b in o["bottles"])
    candidates = [k for k, _ in sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))]
    candidates = candidates[:MAX_CANDIDATE_BOTTLES]

    # 3. Optimization: choose bottles by trying all combinations, from smallest to largest
    best_total, best_combo = -1.0, set()
    for size in range(0, min(req.max_bottles, len(candidates)) + 1):
        for combo in combinations(candidates, size):
            chosen = set(combo)
            makeable = [o for o in options if o["bottles"] <= chosen]
            top = sorted(makeable, key=lambda o: (-o["score"], o["name"]))[:menu_size]
            total = sum(o["score"] for o in top)
            if total > best_total + 1e-9:  # strictly better: ties go to the smaller budget
                best_total, best_combo = total, chosen

    # With the selected bottles, build the final menu prioritizing variety
    best_menu = pick_menu([o for o in options if o["bottles"] <= best_combo], menu_size)

    # 4. Servings and shopping lists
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