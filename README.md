# Smart Home Bar & Cocktail Advisor

A distributed application, built as a 4-layer Service-Oriented Architecture (SOA), that turns a home bar into an
intelligent assistant: starting from the bottles you actually own and your taste preferences, it computes which
cocktails you can make, plans a balanced party menu under a limited shopping budget, and accepts requests in natural
language through a local LLM.

Final project for *Service Design and Engineering* (University of Trento, A.Y. 2026/2027).

---

## Features

* **Persistent inventory and preferences** per user (SQLite). Ingredients are validated against the TheCocktailDB
  catalogue before being saved.
* **Cocktail suggestions** (`suggest`): drinks you can make right now, drinks that are one ingredient away, and the
  bottles that would unlock the most new cocktails.
* **Party menu and shopping optimizer** (`party`): given the number of guests, your tastes and a maximum number of
  bottles to buy, it finds the best combination of bottles and returns a menu with servings and a shopping list that
  separates **bottles** (they count against the budget) from **fresh items and garnishes** (they do not).
* **Natural-language interface** (`ask`): a local LLM (Ollama) translates a free-form sentence into a structured
  request, which is then executed by the same orchestration flows used by the regular commands.
* **Request logging**: every API request is recorded (user, outcome, duration) in a JSON Lines file readable from the
  host, with a small viewer script.

---

## System Architecture

The project is structured around a microservices architecture orchestrated via Docker Compose, paired with a local command-line interface (CLI) client:

* **Data Service (`data-service`)**: Manages data persistence and access to the local SQLite database (`bar.db`).
- **Adapter Service (`adapter-service`)**: Acts as an integration layer for external APIs and services (TheCocktailDB and Ollama).
* **Logic Service (`logic-service`)**: Implements core business logic and recommendation algorithms to suggest drinks based on available ingredients.
* **Process Service (`process-service`)**: Coordinates workflows and communication across the microservices.
* **CLI (`cli`)**: Command-line interface for interacting with the system, checking inventory status, and requesting drink recommendations.

| Layer | Service | Port | Responsibility |
|---|---|:---:|---|
| Process-Centric | `process-service` | 8004 | Single entry point (HTTP Basic Auth). Orchestrates the other services and handles their failures (`502` / `503`). |
| Business Logic | `logic-service` | 8003 | Stateless. Set-based matching for suggestions, taste scoring, bottle vs. fresh classification and combinatorial optimization (`itertools.combinations`) for the party menu. |
| Data | `data-service` | 8002 | SQLite persistence (`bar.db` on a Docker volume). Write endpoints are protected with HTTP Basic Auth. |
| Adapter | `adapter-service` | 8001 | Hides the external services: TheCocktailDB (recipes and ingredient catalogue) and Ollama (natural language to JSON). Normalizes payloads and caches the catalogue. |

```text
                         CLI (cli/cli.py)
                               |
                               v
                 Process-Centric Service  :8004
                 /          |           \
                v           v            v
       Business Logic     Data        Adapter
          :8003          :8002         :8001
                           |          /      \
                        SQLite   TheCocktailDB  Ollama
                                  (external)   (external, local)
```

Only the Process-Centric Service is published to the host: the other services are reachable only inside the Docker
network.

### External services

* **TheCocktailDB**: cocktail recipes and ingredient catalogue (public API).
* **Ollama**: local LLM runtime, used as an external service through the Adapter. The system works without it: only
  the `ask` command depends on it.

### Orchestration scenarios

1. **Add ingredients** (sequential): `Adapter` validates the names against the catalogue, then `Data` saves only the
   valid ones. The answer reports what was added, what was already present and what was ignored.
2. **Suggest** (parallel + sequential): `Data` (inventory) and `Adapter` (recipes) are queried in parallel, then
   `Logic` classifies the cocktails.
3. **Party menu** (parallel + sequential): inventory and preferences from `Data` and recipes from `Adapter` are
   fetched in parallel, then `Logic` finds the optimal bottles and builds the menu.
4. **Natural language** (`ask`): `Adapter` asks the LLM to translate the sentence into a structured request, then the
   Process-Centric Service dispatches it to scenarios 1-3 (or to the preferences update).

The LLM output is never trusted: the Adapter validates and sanitizes every field, and the LLM can only trigger
non-destructive operations (it cannot remove data).

---

## Project Structure

```text
smart-home-bar-advisor/
├── adapter-service/       # External integration and adapter microservice
├── cli/                   # Command-line interface client
├── data-service/          # Data persistence microservice
├── logic-service/         # Business logic and recommendation microservice
├── process-service/       # Workflow orchestration microservice
├── scripts/               # Helper scripts (LLM prompt tester, request log viewer)
├── logs/                  # Request log written by the Process-Centric Service (git-ignored)
├── .env.example           # Environment variables template
├── docker-compose.yml     # Containers, network, volumes, health checks
└── README.md              # Project documentation
```

---

## Prerequisites

To run the project locally, make sure you have installed:
* Docker and Docker Compose
* Python 3.10+ (required to run the CLI client locally)
* *Optional, only for the `ask` command:* [Ollama](https://ollama.com) installed and running on the host, with a
  model pulled, e.g. `ollama pull qwen3.5:4b`

---

## Installation and Setup

1. **Environment Configuration.** Clone the repository and create the `.env` file from the template:
    ```bash
    git clone https://github.com/mikiichillo/smart-home-bar-advisor.git
    cd smart-home-bar-advisor
    cp .env.example .env
    ```
    The defaults work out of the box. Change the passwords in `.env` if you want to.

2. **Start the Microservices.** Build and start all containers in the background using Docker Compose:
    ```bash
    docker compose up --build -d
    ```
    Wait a few seconds and verify that all services are up and running:
    ```bash
    docker compose ps
    ```
    The first request that needs recipes is slower than the others, because the Adapter downloads and caches the
    catalogue.

3. **Run the CLI Client.**
    Navigate to the `cli` directory, activate a virtual environment, install the dependencies, and launch the client:
    ```bash
    cd cli
    python3 -m venv .venv
    source .venv/bin/activate   # On Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    python cli.py
    ```
    Type `status` to check that every service responds.

4. **(Optional) Enable the natural-language interface.** Start the Ollama app on your machine. The containers reach
   it through `OLLAMA_URL` (default `http://host.docker.internal:11434`). The model is set with `OLLAMA_MODEL`.
   If you prefer a containerized Ollama instead, run `docker compose --profile llm up --build -d` and set
   `OLLAMA_URL=http://ollama:11434` in `.env`.

For a demo that shows the real architecture (only the entry point exposed), start with:

```bash
docker compose -f docker-compose.yml up --build -d
```

---

## CLI Usage

At startup the CLI lists the known users and asks which one to use: type a number to pick one, or a new
name to create a user. To skip the menu, set the `BAR_USER` environment variable, e.g.
`BAR_USER=michele python3 cli.py`.

Type `help` for the list of commands, or `help <command>` for details.

| Command | Description |
|---|---|
| `inventory` | Show the ingredients stored in your home bar |
| `add <ing1>, <ing2> ...` | Add ingredients (comma-separated), validated against the catalogue |
| `remove <ingredient>` | Remove an ingredient |
| `ingredients [filter]` | List or search all recognized ingredients |
| `prefs [tastes...]` | Show or set your tastes: `bitter`, `fresh`, `sweet`, `strong`, `low-sugar` (`prefs none` clears) |
| `suggest` | Ready cocktails, one-ingredient-away cocktails and best purchases |
| `party <guests> [max_bottles]` | Optimized party menu, servings and shopping list |
| `ask <sentence>` | Natural-language request (needs Ollama) |
| `user [id]` | Show or change the current user (each user has their own inventory and tastes) |
| `status` | Check that all services are reachable |

### Example session

```text
mixologist [default]> add gin, vodka, lime juice, unobtainium
Aggiunti:        Gin, Vodka, Lime juice
Non riconosciuti: unobtainium   (usa 'ingredients <filtro>' per cercare il nome giusto)

mixologist [default]> prefs fresh low-sugar
Gusti: fresh, low-sugar

mixologist [default]> party 8 2

Festa per 8 ospiti: circa 20 drink
Gusti considerati: fresh, low-sugar

Menu consigliato:
  1. Dragonfly  x 5
     da comprare -> bottiglie: Ginger ale | freschi: Lime
  ...

Lista della spesa
  Bottiglie: Ginger ale
  Freschi:   Lemon Peel, Lemon juice, Lime, Lime Juice
```

### Natural language

```text
mixologist [default]> ask Ho 8 amici stasera, ci piacciono drink freschi e poco dolci e posso prendere al massimo 2 bottiglie

Ho interpretato: festa per 8 ospiti, al massimo 2 bottiglie da comprare, gusti: fresh, low-sugar
Payload: {"intent": "party", "guests": 8, "max_bottles": 2, "preferences": ["fresh", "low-sugar"], "ingredients": []}
...
```

---

## API Documentation

Every service is a FastAPI application with interactive OpenAPI (Swagger) documentation at `/docs`:

| Service | Swagger UI | Available with |
|---|---|---|
| Process-Centric | http://localhost:8004/docs | always |
| Adapter | http://localhost:8001/docs | development override |
| Data | http://localhost:8002/docs | development override |
| Business Logic | http://localhost:8003/docs | development override |

The development override (`docker-compose.override.yml`) is loaded automatically by `docker compose up`.

### Process-Centric Service (public API)

All endpoints except `/health` require HTTP Basic Auth (`API_USER` / `API_PASSWORD`).

| Method | Path | Description | Services involved |
|---|---|---|---|
| GET | `/status` | Health of the underlying services | Adapter, Data, Logic |
| GET | `/ingredients?q=` | Search the ingredient catalogue | Adapter |
| GET | `/users` | List known users | Data |
| GET | `/users/{uid}/inventory` | Read the inventory | Data |
| POST | `/users/{uid}/inventory` | Validate and add ingredients | Adapter, Data |
| DELETE | `/users/{uid}/inventory/{ingredient}` | Remove an ingredient | Data |
| GET / PUT | `/users/{uid}/preferences` | Read / set tastes | Data |
| GET | `/users/{uid}/suggest` | Suggestions | Data, Adapter, Logic |
| POST | `/users/{uid}/party` | Party menu | Data, Adapter, Logic |
| POST | `/users/{uid}/ask` | Natural-language request | Adapter (LLM), then one of the above |

Error handling: `401` wrong credentials, `422` invalid or not understood request, `502` a downstream service
answered with an error, `503` a downstream service is unavailable. `4xx` errors of the underlying services (for
example `404` when removing a missing ingredient) are forwarded unchanged.

Every response carries an `X-Request-ID` header, matching the `id` field of the request log.

### Internal services

| Service | Endpoints |
|---|---|
| Adapter | `GET /ingredients`, `POST /ingredients/validate`, `GET /cocktails`, `POST /nl/parse` |
| Data | `GET/POST /users/{uid}/inventory`, `DELETE /users/{uid}/inventory/{ingredient}`, `GET/PUT /users/{uid}/preferences` (writes require Basic Auth) |
| Logic | `POST /suggest`, `POST /party` |

### Examples

**Add ingredients**: `POST /users/michele/inventory`

```json
{ "ingredients": ["gin", "lime juice", "unobtainium"] }
```

```json
{
  "user_id": "michele",
  "added": ["Gin", "Lime juice"],
  "already_present": [],
  "ignored": ["unobtainium"]
}
```

**Party menu**: `POST /users/michele/party`

```json
{ "guests": 8, "max_bottles": 2 }
```

```json
{
  "guests": 8,
  "total_drinks": 20,
  "preferences_used": ["fresh", "low-sugar"],
  "bottles_to_buy": ["Ginger ale"],
  "fresh_to_buy": ["Lemon Peel", "Lemon juice", "Lime"],
  "menu": [
    {
      "id": "11320",
      "name": "Dragonfly",
      "servings": 5,
      "score": 1.0,
      "bottles_to_buy": ["Ginger ale"],
      "fresh_to_buy": ["Lime"]
    }
  ]
}
```

(`menu` is truncated to one item here; the real answer contains the whole menu.)

**Natural language**: `POST /users/michele/ask`

```json
{ "text": "Ho 8 amici stasera, ci piacciono drink freschi e poco dolci e posso prendere al massimo 2 bottiglie" }
```

```json
{
  "intent": "party",
  "understood": {
    "intent": "party",
    "guests": 8,
    "max_bottles": 2,
    "preferences": ["fresh", "low-sugar"],
    "ingredients": []
  },
  "result": { "...": "same structure as the party menu above" }
}
```

Supported intents: `party`, `suggest`, `add`, `set_preferences`. Anything else is answered with a `422` asking to
rephrase.

**Business Logic, internal**: `POST /party` takes `guests`, `max_bottles`, `inventory`, `preferences`, `recipes` and an
optional `sugar_data` field (reserved for future nutrition data).

---

## Configuration

Set in `.env` (see `.env.example`):

| Variable | Default | Meaning |
|---|---|---|
| `API_USER`, `API_PASSWORD` | `admin` / `changeme` | Credentials of the public API (used by the CLI) |
| `DATA_USER`, `DATA_PASSWORD` | `data` / `changeme` | Credentials the Process-Centric Service uses to write to the Data Service |
| `COCKTAILDB_URL` | TheCocktailDB test API | Recipes and ingredient catalogue |
| `OLLAMA_URL` | `http://host.docker.internal:11434` | Where the Adapter finds Ollama |
| `OLLAMA_MODEL` | `qwen3.5:4b` | LLM model used by `ask` (any installed Ollama model works) |
| `AUDIT_LOG_FILE` | `/logs/requests.jsonl` (set in `docker-compose.yml`) | File where the Process-Centric Service writes the request log. Empty means stdout only. |

The CLI reads `API_URL`, `API_USER`, `API_PASSWORD` and `BAR_USER` from the environment(`BAR_USER` selects the user and skips the startup menu).
---

## Request Logging

The Process-Centric Service writes one JSON line per request, both to the container output and to
`logs/requests.jsonl` (a folder shared with the host and ignored by Git). Requests to `/health` are not logged.

| Field | Meaning |
|---|---|
| `ts` | Timestamp (UTC) |
| `id` | Request id, also returned in the `X-Request-ID` response header |
| `user` | Inventory owner: the `uid` in the URL |
| `auth` | Authenticated account (absent for rejected requests) |
| `method`, `path`, `query` | The request |
| `status`, `ms`, `bytes` | HTTP status, duration and response size |
| `body` | First 300 characters of the request body (POST/PUT/PATCH) |
| `intent` | Intent recognized by the LLM (`ask` only) |

Example line:

```json
{"ts":"2026-12-15T10:05:57+00:00","id":"d4d43d90","user":"marco","auth":"admin","method":"POST","path":"/users/marco/ask","status":200,"ms":45,"bytes":532,"body":"{\"text\":\"Ho 6 amici stasera, freschi\"}","intent":"party"}
```

### Reading the log

A viewer script prints a readable table (times are converted to your local time zone):

```bash
python3 scripts/show_log.py                       # last 20 requests
python3 scripts/show_log.py -n 50 --user michele  # last 50 requests of one user
python3 scripts/show_log.py --errors              # only 4xx and 5xx answers
python3 scripts/show_log.py --body                # also show the request body
```

The file can also be read directly, or the container output can be used:

```bash
tail -f logs/requests.jsonl
docker compose logs --no-log-prefix process-service | grep '^{'
```

### Notes

* The file rotates automatically: 5 MB per file, with 3 older copies (`requests.jsonl.1` to `.3`).
* The file survives `docker compose down`, unlike the container output.
* Passwords and the `Authorization` header are never logged, and response bodies are not stored.
* The `user` field is the `uid` taken from the URL: it is not verified against the credentials (see Design Notes).
* `ask` request bodies contain free text typed by the user: keep `logs/` out of version control.

---

## Design Notes

* **Stateless Business Logic.** It knows neither the database nor the external APIs: it receives everything in the
  request, so it is easy to test and reuse.
* **Fault tolerance.** The Process-Centric Service turns failures of single nodes into coherent HTTP answers. With
  Ollama stopped, `ask` reports it while all the other commands keep working.
* **LLM as a replaceable external service.** Only `ask_ollama` in the Adapter knows about Ollama. Any installed
  model can be used by changing `OLLAMA_MODEL`, and the output is always validated before use.
* **Scope.** Nutrition data (sugar and calories from Open Food Facts) was left out of the first version. The
  `low-sugar` taste uses a static sweetness estimate, and the `sugar_data` field of the party contract is the hook for
  real data.
* **Observability.** The entry point logs every request as a structured JSON line (who, what, outcome, duration).
  The user identifier is a path parameter and is not bound to the credentials, so the log records the *claimed*
  user. Per-user accounts with ownership checks would make it a real audit trail.

---

## Troubleshooting

* **Code changes are not picked up.** The code is copied into the images at build time: rebuild with
  `docker compose up --build -d`.
* **`port is already allocated`.** Another process uses ports 8001-8004 (for example a locally running `uvicorn`).
  Stop it, or find it with `lsof -i :8004`.
* **`ask` says Ollama is unreachable.** Check that the Ollama app is running, that `OLLAMA_URL` in `.env` points to
  `http://host.docker.internal:11434`, and that the model is installed (`ollama list`).
* **A service is not `healthy`.** Read its logs: `docker compose logs <service-name>`.
* **`logs/requests.jsonl` is missing or empty.** Check that `AUDIT_LOG_FILE` and the `./logs:/logs` volume are set
  for `process-service` in `docker-compose.yml`, then rebuild with `docker compose up -d --build process-service`.

---

## Stopping the System

To stop and remove the active containers (the database is kept in the `bar_data` volume):

```bash
docker compose down
```

To also delete the stored inventories and preferences:

```bash
docker compose down -v
```

Neither command deletes the request log in `logs/`: remove it by hand if you want a clean start
(`: > logs/requests.jsonl` empties it).

---

## Author

Michele Chillotti - Service Design and Engineering, University of Trento (A.Y. 2026/2027)