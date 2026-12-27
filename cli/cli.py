"""Interactive CLI for the Smart Home Bar & Cocktail Advisor.

Thin client: translates commands into REST calls to the Process-Centric Service (:8004).
"""
import cmd
import inspect
import json
import os
import re
import shutil
import textwrap
from urllib.parse import quote

import requests

BASE_URL = os.getenv("API_URL", "http://localhost:8004")
AUTH = (os.getenv("API_USER", "admin"), os.getenv("API_PASSWORD", "changeme"))

# order in which commands appear in 'help'
COMMAND_ORDER = ["inventory", "add", "remove", "ingredients", "prefs", "suggest", "party", "ask", "user", "status", "help", "exit"]

USER_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")  # allowed user names

TIMEOUT = 60  # the first request may be slow: the Adapter downloads the catalog
ASK_TIMEOUT = 180  # 'ask' also includes loading the LLM model


# ---------- Printing Utilities ----------

def print_columns(items: list[str], indent: int = 2) -> None:
    """Prints a list of words across multiple columns, adapting to terminal width."""
    if not items:
        return
    width = max(len(i) for i in items) + 2
    total = shutil.get_terminal_size((100, 20)).columns - indent
    per_row = max(1, total // width)
    for start in range(0, len(items), per_row):
        row = items[start:start + per_row]
        print(" " * indent + "".join(item.ljust(width) for item in row).rstrip())


def split_names(arg: str) -> list[str]:
    """Splits names by comma: 'gin, lime juice' -> ['gin', 'lime juice'].
    Without commas, the entire text is treated as a single name ('lime juice' stays together)."""
    return [p.strip().strip("\"'") for p in arg.split(",") if p.strip()]


def describe_error(response: requests.Response) -> str:
    """Converts a server error response into a human-readable message."""
    try:
        detail = response.json().get("detail")
    except ValueError:
        return f"Error {response.status_code}"

    if isinstance(detail, dict):
        if "invalid" in detail and "valid" in detail:
            return (f"Invalid preferences: {', '.join(detail['invalid'])}. "
                    f"Valid options: {', '.join(detail['valid'])}.")
        if "services" in detail:
            down = [s["service"] for s in detail["services"] if not s["up"]]
            return "Unreachable services: " + ", ".join(down)
    if isinstance(detail, list):  # validation error (422)
        return "Invalid parameters (please check the entered values)."
    return str(detail) if detail else f"Error {response.status_code}"


def describe_request(understood: dict) -> str:
    """Summarizes in one sentence the request extracted by the LLM from the text."""
    intent = understood["intent"]
    prefs = ", ".join(understood["preferences"])
    if intent == "party":
        text = f"party for {understood['guests']} guests, maximum {understood['max_bottles']} bottles to buy"
        return text + (f", tastes: {prefs}" if prefs else "")
    if intent == "suggest":
        return "what to make right now and what to buy"
    if intent == "add":
        return "add to inventory: " + ", ".join(understood["ingredients"])
    if intent == "set_preferences":
        return f"set tastes: {prefs}"
    return intent


# ---------- Shell ----------

class Mixologist(cmd.Cmd):
    intro = "\nSmart Home Bar & Cocktail Advisor\nType 'help' for a list of commands.\n"

    def __init__(self) -> None:
        super().__init__()
        self.user_id = os.getenv("BAR_USER", "default")
        self._update_prompt()

    def _update_prompt(self) -> None:
        self.prompt = f"mixologist [{self.user_id}]> "

    def get_names(self):
        # hides internal aliases from the 'help' list (they remain usable)
        return [n for n in super().get_names() if n not in ("do_EOF", "do_quit")]

    def do_help(self, arg):
        """help [command] - shows the list of commands, or details for a specific one"""
        arg = arg.strip()
        if arg:
            func = getattr(self, "do_" + arg, None)
            if func is None:
                print(f"Unknown command: {arg}")
            else:
                print(inspect.cleandoc(func.__doc__ or "No description."))
            return

        names = [n[3:] for n in self.get_names() if n.startswith("do_")]
        names.sort(key=lambda n: (COMMAND_ORDER.index(n) if n in COMMAND_ORDER else len(COMMAND_ORDER), n))

        rows = []
        for name in names:
            first_line = (getattr(self, "do_" + name).__doc__ or "").strip().splitlines()[0]
            usage, _, description = first_line.partition(" - ")
            rows.append((usage or name, description))

        # layout: "  <command> | <description>", with long descriptions wrapped under the description column
        cmd_width = max(len("Command"), *(len(usage) for usage, _ in rows))
        terminal = shutil.get_terminal_size((100, 20)).columns
        desc_width = max(30, terminal - cmd_width - 7)
        longest = max(len(d) for _, d in rows)

        print("\nAvailable commands:\n")
        print(f"  {'Command'.ljust(cmd_width)} | Description")
        print(f"  {'-' * (cmd_width + 1)}+{'-' * (min(longest, desc_width) + 1)}")
        for usage, description in rows:
            lines = textwrap.wrap(description, desc_width, break_on_hyphens=False) or [""]
            print(f"  {usage.ljust(cmd_width)} | {lines[0]}")
            for extra in lines[1:]:
                print(f"  {' ' * cmd_width} | {extra}")
        print("\nType 'help <command>' for details.\n")

    def emptyline(self) -> bool:
        return False  # by default cmd repeats the last command: here it does nothing

    def api(self, method: str, path: str, timeout: int = TIMEOUT, **kwargs):
        """Calls the Process-Centric Service. Returns JSON, or None if an error occurred."""
        try:
            response = requests.request(method, f"{BASE_URL}{path}", auth=AUTH, timeout=timeout, **kwargs)
        except requests.ConnectionError:
            print(f"Error: unable to reach the system at {BASE_URL}. Is it running?")
            return None
        except requests.Timeout:
            print("Error: the system did not respond in time.")
            return None

        if response.status_code == 401:
            print("Error: invalid credentials (check API_USER and API_PASSWORD).")
            return None
        if not response.ok:
            print(f"Error: {describe_error(response)}")
            return None
        return response.json()

    def _uid(self) -> str:
        return quote(self.user_id, safe="")

    # ----- Result printing (shared between commands and 'ask') -----

    def _print_add(self, data: dict) -> None:
        if data["added"]:
            print("Added:           " + ", ".join(data["added"]))
        if data["already_present"]:
            print("Already present: " + ", ".join(data["already_present"]))
        if data["ignored"]:
            print("Unrecognized:    " + ", ".join(data["ignored"])
                  + "   (use 'ingredients <filter>' to search for the exact name)")

    def _print_prefs(self, data: dict) -> None:
        current = data["preferences"]
        print("Tastes: " + (", ".join(current) if current else "none set"))

    def _print_suggest(self, data: dict) -> None:
        print(f"\nReady to make ({len(data['ready'])}):")
        if data["ready"]:
            print_columns([r["name"] for r in data["ready"]])
        else:
            print("  none")

        print(f"\nOne ingredient away ({len(data['one_missing'])}):")
        for r in data["one_missing"][:15]:
            print(f"  • {r['name']}  (missing: {r['missing']})")
        if len(data["one_missing"]) > 15:
            print(f"  ... and {len(data['one_missing']) - 15} more")

        if data["shopping_tips"]:
            print("\nWhat to buy (ingredients that unlock the most cocktails):")
            for tip in data["shopping_tips"][:8]:
                print(f"  • {tip['ingredient']}: +{tip['unlocks']}")
        print()

    def _print_party(self, data: dict) -> None:
        print(f"\nParty for {data['guests']} guests: about {data['total_drinks']} drinks")
        prefs = data["preferences_used"]
        print("Tastes considered: " + (", ".join(prefs) if prefs else "none"))

        if not data["menu"]:
            print("\nNo cocktails can be made within this budget. "
                  "Add ingredients with 'add' or increase the number of bottles to buy.\n")
            return

        print("\nRecommended menu:")
        for i, item in enumerate(data["menu"], 1):
            print(f"  {i}. {item['name']}  x {item['servings']}")
            extra = []
            if item["bottles_to_buy"]:
                extra.append("bottles: " + ", ".join(item["bottles_to_buy"]))
            if item["fresh_to_buy"]:
                extra.append("fresh: " + ", ".join(item["fresh_to_buy"]))
            if extra:
                print("     to buy -> " + " | ".join(extra))

        print("\nShopping list")
        print("  Bottles: " + (", ".join(data["bottles_to_buy"]) or "none, you already have everything"))
        print("  Fresh:   " + (", ".join(data["fresh_to_buy"]) or "none"))
        print()


    # ----- User selection -----

    def choose_user(self) -> bool:
        """Show the known users and let the person pick one, or type a new name.

        Returns False if the person quits (Ctrl+D / Ctrl+C) at the prompt.
        """
        data = self.api("GET", "/users")
        if data is None:  # the system is not reachable: start anyway, commands will report the error
            print(f"Could not load the user list: continuing as '{self.user_id}'.\n")
            return True

        users = data["users"]
        print("Who are you?\n")
        if users:
            for number, name in enumerate(users, 1):
                print(f"  {number}) {name}")
        else:
            print("  (no users yet)")
        print("\nType a number to pick a user, or a new name to create one.")

        while True:
            try:
                answer = input(f"User [{self.user_id}]: ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return False

            if not answer:  # Enter keeps the default
                break
            if answer.isdigit():
                if 1 <= int(answer) <= len(users):
                    self.user_id = users[int(answer) - 1]
                    break
                print("Pick one of the listed numbers, or type a name.")
                continue

            existing = next((u for u in users if u.casefold() == answer.casefold()), None)
            if existing:
                self.user_id = existing
                break
            if not USER_NAME_RE.match(answer):
                print("Names can contain letters, digits, '.', '_' and '-' (max 32 characters).")
                continue
            self.user_id = answer
            print(f"New user '{answer}': it will be saved as soon as you add something.")
            break

        self._update_prompt()
        print()
        return True
    
    # ----- Status -----

    def do_status(self, _):
        """status - verifies that all services are reachable"""
        if self.api("GET", "/status") is not None:
            print("All services are responding.")

    # ----- Inventory -----

    def do_inventory(self, _):
        """inventory - shows the ingredients saved in your home bar"""
        data = self.api("GET", f"/users/{self._uid()}/inventory")
        if data is None:
            return
        items = data["ingredients"]
        if not items:
            print("Your inventory is empty. Use 'add <ingredient> ...' to add bottles.")
            return
        print(f"Inventory for '{self.user_id}' ({len(items)}):")
        print_columns(items)

    def do_add(self, arg):
        """add <ing1>, <ing2> ... - adds ingredients to the inventory

        Ingredients are separated by commas and validated against the catalog.
        Examples:  add gin   |   add gin, lime juice, campari
        """
        names = split_names(arg)
        if not names:
            print("Usage: add <ingredient>[, <ingredient> ...]")
            return
        data = self.api("POST", f"/users/{self._uid()}/inventory", json={"ingredients": names})
        if data is not None:
            self._print_add(data)

    def do_remove(self, arg):
        """remove <ingredient> - removes a finished ingredient

        Example:  remove lime juice
        """
        name = arg.strip()
        if not name:
            print("Usage: remove <ingredient>")
            return
        data = self.api("DELETE", f"/users/{self._uid()}/inventory/{quote(name, safe='')}")
        if data is not None:
            print(f"Removed: {data['removed']}")

    def do_ingredients(self, arg):
        """ingredients [filter] - lists (or searches) ingredients recognized by the system"""
        q = arg.strip()
        data = self.api("GET", "/ingredients", params={"q": q} if q else None)
        if data is None:
            return
        if data["count"] == 0:
            print(f"No ingredients match '{q}'.")
            return
        print(f"{data['count']} ingredients" + (f" containing '{q}'" if q else "") + ":")
        print_columns(data["ingredients"])

    # ----- Preferences -----

    def do_prefs(self, arg):
        """prefs [tastes...] - shows or sets your tastes

        Valid tastes: bitter, fresh, sweet, strong, low-sugar.
        Examples:  prefs fresh low-sugar   |   prefs none (clears all)
        """
        words = arg.lower().replace(",", " ").split()
        if not words:
            data = self.api("GET", f"/users/{self._uid()}/preferences")
        else:
            prefs = [] if words == ["none"] else words
            data = self.api("PUT", f"/users/{self._uid()}/preferences", json={"preferences": prefs})
        if data is not None:
            self._print_prefs(data)

    # ----- Recommendations -----

    def do_suggest(self, _):
        """suggest - ready cocktails, one-ingredient-away cocktails, and best purchases"""
        data = self.api("GET", f"/users/{self._uid()}/suggest")
        if data is not None:
            self._print_suggest(data)

    def do_party(self, arg):
        """party <guests> [max_bottles] - optimized menu for a party

        max_bottles is the maximum number of bottles to buy (default 2).
        Example:  party 8 2
        """
        parts = arg.split()
        try:
            guests = int(parts[0])
            max_bottles = int(parts[1]) if len(parts) > 1 else 2
        except (IndexError, ValueError):
            print("Usage: party <guests> [max_bottles]   example: party 8 2")
            return

        data = self.api("POST", f"/users/{self._uid()}/party",
                        json={"guests": guests, "max_bottles": max_bottles})
        if data is not None:
            self._print_party(data)

    # ----- Natural language -----

    def do_ask(self, arg):
        """ask <sentence> - natural language request (local LLM)

        The LLM translates the sentence into a structured request, then the system executes it.
        Understands: parties, what to make/buy, new ingredients, tastes.
        Example:  ask I have 8 friends over tonight, we like fresh and low-sugar drinks
                  and I can buy at most 2 bottles
        """
        text = arg.strip()
        if not text:
            print("Usage: ask <sentence>   example: ask I have 8 friends over tonight and can buy 2 bottles")
            return

        print("Interpreting your request (the first time may take a few seconds)...")
        data = self.api("POST", f"/users/{self._uid()}/ask", timeout=ASK_TIMEOUT, json={"text": text})
        if data is None:
            return

        print("\nUnderstood: " + describe_request(data["understood"]))
        print("Payload: " + json.dumps(data["understood"], ensure_ascii=False))

        result = data["result"]
        intent = data["intent"]
        if intent == "party":
            self._print_party(result)
        elif intent == "suggest":
            self._print_suggest(result)
        elif intent == "add":
            self._print_add(result)
        elif intent == "set_preferences":
            self._print_prefs(result)

    # ----- User and exit -----

    def do_user(self, arg):
        """user [id] - shows or switches the current user

        Each user has their own inventory and tastes.
        """
        new_id = arg.strip()
        if new_id:
            self.user_id = new_id
            self._update_prompt()
        print(f"Current user: {self.user_id}")

    def do_exit(self, _):
        """exit - exits the shell"""
        print("See you next time!")
        return True

    do_quit = do_exit
    do_EOF = do_exit


if __name__ == "__main__":
    try:
        shell = Mixologist()
        print(shell.intro)
        # BAR_USER set in the environment skips the selection menu
        if "BAR_USER" in os.environ or shell.choose_user():
            shell.cmdloop(intro="")
    except KeyboardInterrupt:
        print("\nSee you next time!")