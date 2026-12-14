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

---

## System Architecture

The project is structured around a microservices architecture orchestrated via Docker Compose, paired with a local command-line interface (CLI) client:

* **Data Service (`data-service`)**: Manages data persistence and access to the local SQLite database (`bar.db`).
* **Adapter Service (`adapter-service`)**: Acts as an integration layer for external APIs or services [specify the external service here, e.g., cocktail database API or smart home integrations].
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

### Natural language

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

---

## Author

Michele Chillotti - Service Design and Engineering, University of Trento (A.Y. 2026/2027)