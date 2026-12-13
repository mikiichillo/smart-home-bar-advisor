# Smart Home Bar Advisor

4-layer Service-Oriented Architecture (SOA) for home bar inventory management, combinatorial party menu optimization, and natural-language cocktail recommendations.

---

## System Architecture

The project is structured around a microservices architecture orchestrated via Docker Compose, paired with a local command-line interface (CLI) client:

* **Data Service (`data-service`)**: Manages data persistence and access to the local SQLite database (`bar.db`).
* **Adapter Service (`adapter-service`)**: Acts as an integration layer for external APIs or services [specify the external service here, e.g., cocktail database API or smart home integrations].
* **Logic Service (`logic-service`)**: Implements core business logic and recommendation algorithms to suggest drinks based on available ingredients.
* **Process Service (`process-service`)**: Coordinates workflows and communication across the microservices.
* **CLI (`cli`)**: Command-line interface for interacting with the system, checking inventory status, and requesting drink recommendations.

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
├── docker-compose.yml     # Container and network configuration
└── README.md              # Project documentation
```

---

## Prerequisites

To run the project locally, make sure you have installed:
- Docker and Docker Compose
- Python 3.10+ (required to run the CLI client locally)

---

## Installation and Setup

1. Environment Configuration

Clone the repository and create the .env file from the provided template:
    ```bash
    git clone https://github.com/mikiichillo/smart-home-bar-advisor.git
    cd smart-home-bar-advisor
    cp .env.example .env
    ```

2. Start the Microservices

Build and start all containers in the background using Docker Compose:
    ```bash
    docker compose up --build -d
    ```
    Verify that all services are up and running:
    ```bash
    docker compose ps
    ```

3. Run the CLI Client

Navigate to the ```cli``` directory, activate a virtual environment, install the dependencies, and launch the client:
    ```bash
    cd cli
    python3 -m venv .venv
    source .venv/bin/activate   # On Windows: .venv\Scripts\activate
    pip install -r requirements.txt
    python cli.py
    ```

---

## Usage Examples

#TODO


---

## Stopping the System

To stop and remove the active containers:

```bash
docker compose down
```

---

## Author

Michele Chillotti - Course of Software Design and Engineering for the University of Trento (A.Y. 2026/2027)