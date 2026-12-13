"""Process-Centric Service (:8004): unico punto d'ingresso, orchestra Adapter, Data e Logic."""
import asyncio
import os
import secrets
from urllib.parse import quote

import httpx
from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel, Field

ADAPTER_URL = os.getenv("ADAPTER_URL", "http://localhost:8001")
DATA_URL = os.getenv("DATA_URL", "http://localhost:8002")
LOGIC_URL = os.getenv("LOGIC_URL", "http://localhost:8003")

API_USER = os.getenv("API_USER", "admin")
API_PASSWORD = os.getenv("API_PASSWORD", "changeme")
# credenziali con cui il PCS scrive sul Data Service
DATA_AUTH = (os.getenv("DATA_USER", "data"), os.getenv("DATA_PASSWORD", "changeme"))

# la prima chiamata all'Adapter scarica tutto il catalogo e può essere lenta
TIMEOUT = httpx.Timeout(30.0)

app = FastAPI(title="Process-Centric Service", version="0.2.0")
security = HTTPBasic()


# ---------- Sicurezza ----------

def require_auth(creds: HTTPBasicCredentials = Depends(security)) -> str:
    ok_user = secrets.compare_digest(creds.username, API_USER)
    ok_pass = secrets.compare_digest(creds.password, API_PASSWORD)
    if not (ok_user and ok_pass):
        raise HTTPException(
            status_code=401,
            detail="Credenziali non valide",
            headers={"WWW-Authenticate": "Basic"},
        )
    return creds.username


# ---------- Chiamate ai servizi sottostanti ----------

async def call(client: httpx.AsyncClient, service: str, method: str, url: str, **kwargs):
    """Chiama un servizio e traduce gli errori in risposte HTTP coerenti.

    - servizio spento o troppo lento      -> 503 Service Unavailable
    - risposta 5xx o non valida           -> 502 Bad Gateway
    - errore 4xx (es. 404, 400)           -> inoltrato così com'è al client
    """
    try:
        response = await client.request(method, url, **kwargs)
    except (httpx.ConnectError, httpx.TimeoutException):
        raise HTTPException(status_code=503, detail=f"Servizio '{service}' non disponibile")
    except httpx.HTTPError:
        raise HTTPException(status_code=502, detail=f"Errore di comunicazione con '{service}'")

    if response.status_code >= 500:
        raise HTTPException(status_code=502, detail=f"Il servizio '{service}' ha risposto con un errore")
    if response.status_code >= 400:
        try:
            detail = response.json().get("detail", "Richiesta non valida")
        except ValueError:
            detail = "Richiesta non valida"
        raise HTTPException(status_code=response.status_code, detail=detail)

    try:
        return response.json()
    except ValueError:
        raise HTTPException(status_code=502, detail=f"Risposta non valida da '{service}'")


# ---------- Modelli ----------

class IngredientsIn(BaseModel):
    ingredients: list[str]


class PreferencesIn(BaseModel):
    preferences: list[str]


class PartyIn(BaseModel):
    guests: int = Field(ge=1, le=200)
    max_bottles: int = Field(default=2, ge=0, le=4)
    preferences: list[str] | None = None  # se assenti si usano quelle salvate


# ---------- Stato ----------

@app.get("/health")
def health():
    return {"service": "process", "status": "ok"}


async def _check(client: httpx.AsyncClient, name: str, url: str) -> dict:
    try:
        r = await client.get(f"{url}/health", timeout=3.0)
        return {"service": name, "up": r.status_code == 200}
    except httpx.HTTPError:
        return {"service": name, "up": False}


@app.get("/status")
async def status(_: str = Depends(require_auth)):
    """Verifica in parallelo che i servizi sottostanti rispondano."""
    async with httpx.AsyncClient() as client:
        results = await asyncio.gather(
            _check(client, "adapter", ADAPTER_URL),
            _check(client, "data", DATA_URL),
            _check(client, "logic", LOGIC_URL),
        )
    if not all(r["up"] for r in results):
        raise HTTPException(status_code=503, detail={"services": results})
    return {"services": results}


# ---------- Catalogo ----------

@app.get("/ingredients")
async def ingredients(q: str | None = None, _: str = Depends(require_auth)):
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await call(client, "adapter", "GET", f"{ADAPTER_URL}/ingredients",
                          params={"q": q} if q else None)


# ---------- Inventario ----------

@app.get("/users/{uid}/inventory")
async def get_inventory(uid: str, _: str = Depends(require_auth)):
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await call(client, "data", "GET", f"{DATA_URL}/users/{uid}/inventory")


@app.post("/users/{uid}/inventory")
async def add_inventory(uid: str, body: IngredientsIn, _: str = Depends(require_auth)):
    """Scenario 1 (sequenziale): Adapter valida i nomi -> Data salva solo i validi."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        checked = await call(client, "adapter", "POST", f"{ADAPTER_URL}/ingredients/validate",
                             json={"names": body.ingredients})

        saved = {"added": [], "already_present": []}
        if checked["valid"]:
            saved = await call(client, "data", "POST", f"{DATA_URL}/users/{uid}/inventory",
                               json={"ingredients": checked["valid"]}, auth=DATA_AUTH)

    return {
        "user_id": uid,
        "added": saved["added"],
        "already_present": saved["already_present"],
        "ignored": checked["invalid"],
    }


@app.delete("/users/{uid}/inventory/{ingredient}")
async def remove_inventory(uid: str, ingredient: str, _: str = Depends(require_auth)):
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await call(client, "data", "DELETE",
                          f"{DATA_URL}/users/{uid}/inventory/{quote(ingredient, safe='')}",
                          auth=DATA_AUTH)


# ---------- Preferenze ----------

@app.get("/users/{uid}/preferences")
async def get_preferences(uid: str, _: str = Depends(require_auth)):
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await call(client, "data", "GET", f"{DATA_URL}/users/{uid}/preferences")


@app.put("/users/{uid}/preferences")
async def set_preferences(uid: str, body: PreferencesIn, _: str = Depends(require_auth)):
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await call(client, "data", "PUT", f"{DATA_URL}/users/{uid}/preferences",
                          json={"preferences": body.preferences}, auth=DATA_AUTH)


# ---------- Raccomandazioni ----------

@app.get("/users/{uid}/suggest")
async def suggest(uid: str, _: str = Depends(require_auth)):
    """Scenario 2 (parallelo + sequenziale): Data e Adapter insieme -> poi Logic."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        inventory, cocktails = await asyncio.gather(
            call(client, "data", "GET", f"{DATA_URL}/users/{uid}/inventory"),
            call(client, "adapter", "GET", f"{ADAPTER_URL}/cocktails"),
        )
        return await call(client, "logic", "POST", f"{LOGIC_URL}/suggest", json={
            "inventory": inventory["ingredients"],
            "recipes": cocktails["cocktails"],
        })


@app.post("/users/{uid}/party")
async def party(uid: str, body: PartyIn, _: str = Depends(require_auth)):
    """Scenario 3 (parallelo + sequenziale): inventario, preferenze e ricette insieme -> Logic."""
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        inventory, stored_prefs, cocktails = await asyncio.gather(
            call(client, "data", "GET", f"{DATA_URL}/users/{uid}/inventory"),
            call(client, "data", "GET", f"{DATA_URL}/users/{uid}/preferences"),
            call(client, "adapter", "GET", f"{ADAPTER_URL}/cocktails"),
        )
        preferences = body.preferences if body.preferences is not None else stored_prefs["preferences"]
        return await call(client, "logic", "POST", f"{LOGIC_URL}/party", json={
            "guests": body.guests,
            "max_bottles": body.max_bottles,
            "inventory": inventory["ingredients"],
            "preferences": preferences,
            "recipes": cocktails["cocktails"],
        })