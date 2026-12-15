"""Process-Centric Service (:8004): unico punto d'ingresso, orchestra Adapter, Data e Logic."""
import asyncio
import json
import logging
import os
import secrets
import sys
import time
import uuid
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from urllib.parse import quote

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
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
# per 'ask' serve più tempo: include il caricamento del modello LLM
ASK_TIMEOUT = httpx.Timeout(180.0)

DEFAULT_MAX_BOTTLES = 2

app = FastAPI(title="Process-Centric Service", version="0.3.0")
security = HTTPBasic()


# ---------- Sicurezza ----------

def require_auth(request: Request, creds: HTTPBasicCredentials = Depends(security)) -> str:
    ok_user = secrets.compare_digest(creds.username, API_USER)
    ok_pass = secrets.compare_digest(creds.password, API_PASSWORD)
    if not (ok_user and ok_pass):
        raise HTTPException(
            status_code=401,
            detail="Credenziali non valide",
            headers={"WWW-Authenticate": "Basic"},
        )
    request.state.auth_user = creds.username  # lo legge il log delle richieste
    return creds.username


# ---------- Log delle richieste ----------

audit = logging.getLogger("audit")
audit.setLevel(logging.INFO)
audit.propagate = False
_handler = logging.StreamHandler(sys.stdout)
_handler.setFormatter(logging.Formatter("%(message)s"))
audit.addHandler(_handler)

# Se impostato, le righe di log vengono scritte anche su un file (leggibile fuori dal container).
# Il file ruota da solo: al massimo 5 MB ciascuno, più 3 copie precedenti.
LOG_FILE = os.getenv("AUDIT_LOG_FILE", "")
if LOG_FILE:
    try:
        os.makedirs(os.path.dirname(LOG_FILE) or ".", exist_ok=True)
        _file_handler = RotatingFileHandler(LOG_FILE, maxBytes=5_000_000, backupCount=3, encoding="utf-8")
        _file_handler.setFormatter(logging.Formatter("%(message)s"))
        audit.addHandler(_file_handler)
    except OSError as exc:  # un problema col file non deve impedire al servizio di partire
        print(f"ATTENZIONE: impossibile scrivere il log su {LOG_FILE}: {exc}", flush=True)

LOG_BODY_MAX = 300            # caratteri del corpo della richiesta da registrare
LOG_SKIP_PATHS = {"/health"}  # i controlli di Docker sarebbero un rumore continuo


@app.middleware("http")
async def audit_log(request: Request, call_next):
    """Registra una riga JSON per ogni richiesta: chi, cosa, esito e durata."""
    if request.url.path in LOG_SKIP_PATHS:
        return await call_next(request)

    request_id = uuid.uuid4().hex[:8]
    started = time.perf_counter()
    body = ""
    if request.method in ("POST", "PUT", "PATCH"):
        body = (await request.body())[:LOG_BODY_MAX].decode("utf-8", errors="replace")

    status_code, size = 500, None
    try:
        response = await call_next(request)
        status_code = response.status_code
        size = response.headers.get("content-length")
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "id": request_id,
            "user": request.scope.get("path_params", {}).get("uid"),  # utente dell'inventario
            "auth": getattr(request.state, "auth_user", None),        # account autenticato
            "method": request.method,
            "path": request.url.path,
            "query": request.url.query or None,
            "status": status_code,
            "ms": round((time.perf_counter() - started) * 1000),
            "bytes": int(size) if size else None,
            "body": body or None,
            "intent": getattr(request.state, "intent", None),
        }
        audit.info(json.dumps({k: v for k, v in record.items() if v is not None},
                              ensure_ascii=False, separators=(",", ":")))


# ---------- Chiamate ai servizi sottostanti ----------

def _text_detail(response: httpx.Response, default: str) -> str:
    """Messaggio d'errore del servizio, se è un testo; altrimenti quello di default."""
    try:
        detail = response.json().get("detail")
    except ValueError:
        return default
    return detail if isinstance(detail, str) else default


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
        # un 503 del servizio (es. Ollama spento dietro l'Adapter) resta un 503
        code = 503 if response.status_code == 503 else 502
        raise HTTPException(
            status_code=code,
            detail=_text_detail(response, f"Il servizio '{service}' ha risposto con un errore"),
        )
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


# ---------- Flussi riutilizzabili (usati sia dagli endpoint sia da 'ask') ----------

async def run_add(client: httpx.AsyncClient, uid: str, names: list[str]) -> dict:
    """Sequenziale: Adapter valida i nomi -> Data salva solo i validi."""
    checked = await call(client, "adapter", "POST", f"{ADAPTER_URL}/ingredients/validate",
                         json={"names": names})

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


async def run_set_preferences(client: httpx.AsyncClient, uid: str, preferences: list[str]) -> dict:
    return await call(client, "data", "PUT", f"{DATA_URL}/users/{uid}/preferences",
                      json={"preferences": preferences}, auth=DATA_AUTH)


async def run_suggest(client: httpx.AsyncClient, uid: str) -> dict:
    """Parallelo + sequenziale: Data e Adapter insieme -> poi Logic."""
    inventory, cocktails = await asyncio.gather(
        call(client, "data", "GET", f"{DATA_URL}/users/{uid}/inventory"),
        call(client, "adapter", "GET", f"{ADAPTER_URL}/cocktails"),
    )
    return await call(client, "logic", "POST", f"{LOGIC_URL}/suggest", json={
        "inventory": inventory["ingredients"],
        "recipes": cocktails["cocktails"],
    })


async def run_party(client: httpx.AsyncClient, uid: str, guests: int, max_bottles: int,
                    preferences: list[str] | None) -> dict:
    """Parallelo + sequenziale: inventario, preferenze e ricette insieme -> Logic."""
    inventory, stored_prefs, cocktails = await asyncio.gather(
        call(client, "data", "GET", f"{DATA_URL}/users/{uid}/inventory"),
        call(client, "data", "GET", f"{DATA_URL}/users/{uid}/preferences"),
        call(client, "adapter", "GET", f"{ADAPTER_URL}/cocktails"),
    )
    prefs = preferences if preferences is not None else stored_prefs["preferences"]
    return await call(client, "logic", "POST", f"{LOGIC_URL}/party", json={
        "guests": guests,
        "max_bottles": max_bottles,
        "inventory": inventory["ingredients"],
        "preferences": prefs,
        "recipes": cocktails["cocktails"],
    })


# ---------- Modelli ----------

class IngredientsIn(BaseModel):
    ingredients: list[str]


class PreferencesIn(BaseModel):
    preferences: list[str]


class PartyIn(BaseModel):
    guests: int = Field(ge=1, le=200)
    max_bottles: int = Field(default=2, ge=0, le=4)
    preferences: list[str] | None = None  # se assenti si usano quelle salvate


class AskIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)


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
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await run_add(client, uid, body.ingredients)


@app.delete("/users/{uid}/inventory/{ingredient}")
async def remove_inventory(uid: str, ingredient: str, _: str = Depends(require_auth)):
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await call(client, "data", "DELETE",
                          f"{DATA_URL}/users/{uid}/inventory/{quote(ingredient, safe='')}", auth=DATA_AUTH)


# ---------- Preferenze ----------

@app.get("/users/{uid}/preferences")
async def get_preferences(uid: str, _: str = Depends(require_auth)):
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await call(client, "data", "GET", f"{DATA_URL}/users/{uid}/preferences")


@app.put("/users/{uid}/preferences")
async def set_preferences(uid: str, body: PreferencesIn, _: str = Depends(require_auth)):
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await run_set_preferences(client, uid, body.preferences)


# ---------- Raccomandazioni ----------

@app.get("/users/{uid}/suggest")
async def suggest(uid: str, _: str = Depends(require_auth)):
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await run_suggest(client, uid)


@app.post("/users/{uid}/party")
async def party(uid: str, body: PartyIn, _: str = Depends(require_auth)):
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await run_party(client, uid, body.guests, body.max_bottles, body.preferences)


# ---------- Linguaggio naturale ----------

@app.post("/users/{uid}/ask")
async def ask(uid: str, body: AskIn, request: Request, _: str = Depends(require_auth)):
    """Scenario 4: l'Adapter (LLM) traduce la frase, poi il PCS la smista verso i flussi esistenti."""
    async with httpx.AsyncClient(timeout=ASK_TIMEOUT) as client:
        understood = await call(client, "adapter", "POST", f"{ADAPTER_URL}/nl/parse", json={"text": body.text})
        intent = understood["intent"]

        if intent == "party":
            if not understood["guests"]:
                raise HTTPException(status_code=422, detail="Non ho capito per quanti ospiti: indica il numero di persone.")
            if understood["max_bottles"] is None:
                understood["max_bottles"] = DEFAULT_MAX_BOTTLES
            result = await run_party(client, uid, understood["guests"], understood["max_bottles"],
                                     understood["preferences"] or None)
        elif intent == "suggest":
            result = await run_suggest(client, uid)
        elif intent == "add":
            if not understood["ingredients"]:
                raise HTTPException(status_code=422, detail="Non ho capito quali ingredienti aggiungere.")
            result = await run_add(client, uid, understood["ingredients"])
        elif intent == "set_preferences":
            if not understood["preferences"]:
                raise HTTPException(status_code=422, detail="Non ho capito quali gusti impostare.")
            result = await run_set_preferences(client, uid, understood["preferences"])
        else:
            raise HTTPException(status_code=422, detail="Non ho capito la richiesta. Prova a riformularla o usa un comando (help).")

        request.state.intent = intent  # finisce nel log della richiesta
        
    return {"intent": intent, "understood": understood, "result": result}


# ---------- Log delle richieste ----------

audit = logging.getLogger("audit")
audit.setLevel(logging.INFO)
audit.propagate = False
_handler = logging.StreamHandler(sys.stdout)
_handler.setFormatter(logging.Formatter("%(message)s"))
audit.addHandler(_handler)

LOG_BODY_MAX = 300            # caratteri del corpo della richiesta da registrare
LOG_SKIP_PATHS = {"/health"}  # i controlli di Docker sarebbero un rumore continuo


@app.middleware("http")
async def audit_log(request: Request, call_next):
    """Registra una riga JSON per ogni richiesta: chi, cosa, esito e durata."""
    if request.url.path in LOG_SKIP_PATHS:
        return await call_next(request)

    request_id = uuid.uuid4().hex[:8]
    started = time.perf_counter()
    body = ""
    if request.method in ("POST", "PUT", "PATCH"):
        body = (await request.body())[:LOG_BODY_MAX].decode("utf-8", errors="replace")

    status_code, size = 500, None
    try:
        response = await call_next(request)
        status_code = response.status_code
        size = response.headers.get("content-length")
        response.headers["X-Request-ID"] = request_id
        return response
    finally:
        record = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "id": request_id,
            "user": request.scope.get("path_params", {}).get("uid"),  # utente dell'inventario
            "auth": getattr(request.state, "auth_user", None),        # account autenticato
            "method": request.method,
            "path": request.url.path,
            "query": request.url.query or None,
            "status": status_code,
            "ms": round((time.perf_counter() - started) * 1000),
            "bytes": int(size) if size else None,
            "body": body or None,
            "intent": getattr(request.state, "intent", None),
        }
        audit.info(json.dumps({k: v for k, v in record.items() if v is not None},
                              ensure_ascii=False, separators=(",", ":")))