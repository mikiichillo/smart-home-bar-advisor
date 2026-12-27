import os
import secrets
import sqlite3
from contextlib import asynccontextmanager, closing

from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from pydantic import BaseModel

DB_PATH = os.getenv("DB_PATH", "bar.db")
DATA_USER = os.getenv("DATA_USER", "data")
DATA_PASSWORD = os.getenv("DATA_PASSWORD", "changeme")
VALID_PREFERENCES = {"bitter", "fresh", "sweet", "strong", "low-sugar"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS inventory (
    user_id    TEXT NOT NULL,
    ingredient TEXT NOT NULL COLLATE NOCASE,
    PRIMARY KEY (user_id, ingredient)
);
CREATE TABLE IF NOT EXISTS preferences (
    user_id    TEXT NOT NULL,
    preference TEXT NOT NULL,
    PRIMARY KEY (user_id, preference)
);
"""


def get_conn() -> sqlite3.Connection:
    folder = os.path.dirname(DB_PATH)
    if folder:
        os.makedirs(folder, exist_ok=True)
    return sqlite3.connect(DB_PATH)


@asynccontextmanager
async def lifespan(app: FastAPI):
    with closing(get_conn()) as conn:
        conn.executescript(SCHEMA)
        conn.commit()
    yield


app = FastAPI(title="Data Service", version="0.1.0", lifespan=lifespan)
security = HTTPBasic()


def require_auth(creds: HTTPBasicCredentials = Depends(security)) -> str:
    ok_user = secrets.compare_digest(creds.username, DATA_USER)
    ok_pass = secrets.compare_digest(creds.password, DATA_PASSWORD)
    if not (ok_user and ok_pass):
        raise HTTPException(
            status_code=401,
            detail="Invalid credentials",
            headers={"WWW-Authenticate": "Basic"},
        )
    return creds.username


class IngredientsIn(BaseModel):
    ingredients: list[str]


class PreferencesIn(BaseModel):
    preferences: list[str]


@app.get("/health")
def health():
    return {"service": "data", "status": "ok"}



# ---------- Users ----------

@app.get("/users")
def list_users():
    """All user ids that have at least one saved ingredient or preference."""
    with closing(get_conn()) as conn:
        rows = conn.execute(
            "SELECT user_id FROM inventory UNION SELECT user_id FROM preferences"
        ).fetchall()
    return {"users": sorted((r[0] for r in rows), key=str.casefold)}


# ---------- Inventory ----------

@app.get("/users/{user_id}/inventory")
def get_inventory(user_id: str):
    with closing(get_conn()) as conn:
        rows = conn.execute(
            "SELECT ingredient FROM inventory WHERE user_id = ? ORDER BY ingredient",
            (user_id,),
        ).fetchall()
    return {"user_id": user_id, "ingredients": [r[0] for r in rows]}


@app.post("/users/{user_id}/inventory")
def add_inventory(user_id: str, body: IngredientsIn, _: str = Depends(require_auth)):
    added, already_present = [], []
    with closing(get_conn()) as conn:
        for name in body.ingredients:
            name = name.strip()
            if not name:
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO inventory (user_id, ingredient) VALUES (?, ?)",
                (user_id, name),
            )
            (added if cur.rowcount else already_present).append(name)
        conn.commit()
    return {"user_id": user_id, "added": added, "already_present": already_present}


@app.delete("/users/{user_id}/inventory/{ingredient}")
def remove_inventory(user_id: str, ingredient: str, _: str = Depends(require_auth)):
    with closing(get_conn()) as conn:
        cur = conn.execute(
            "DELETE FROM inventory WHERE user_id = ? AND ingredient = ?",
            (user_id, ingredient),
        )
        conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail=f"'{ingredient}' is not in the inventory")
    return {"user_id": user_id, "removed": ingredient}


# ---------- Preferences ----------

@app.get("/users/{user_id}/preferences")
def get_preferences(user_id: str):
    with closing(get_conn()) as conn:
        rows = conn.execute(
            "SELECT preference FROM preferences WHERE user_id = ? ORDER BY preference",
            (user_id,),
        ).fetchall()
    return {"user_id": user_id, "preferences": [r[0] for r in rows]}


@app.put("/users/{user_id}/preferences")
def set_preferences(user_id: str, body: PreferencesIn, _: str = Depends(require_auth)):
    prefs = {p.strip().lower() for p in body.preferences if p.strip()}
    invalid = sorted(prefs - VALID_PREFERENCES)
    if invalid:
        raise HTTPException(
            status_code=400,
            detail={"invalid": invalid, "valid": sorted(VALID_PREFERENCES)},
        )
    with closing(get_conn()) as conn:
        conn.execute("DELETE FROM preferences WHERE user_id = ?", (user_id,))
        conn.executemany(
            "INSERT INTO preferences (user_id, preference) VALUES (?, ?)",
            [(user_id, p) for p in sorted(prefs)],
        )
        conn.commit()
    return {"user_id": user_id, "preferences": sorted(prefs)}