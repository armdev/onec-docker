"""An AI agent on a local Ollama model that works with 1C through the MCP server.

Run with:
  python -m onec_ai.agent                     interactive chat
  python -m onec_ai.agent "Какие остатки на счете 51?"   one question

The agent lists the tools of the MCP server, gives them to the model with the Ollama chat
API and runs the tool calls the model makes until it answers.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from datetime import date
from typing import Any

import httpx
from mcp import Client

from .config import settings
from .prompts import ACCOUNTANT_PROMPT

# A tool result longer than this is cut, so it fits the context of a small model
MAX_TOOL_CHARS = 12000


def system_prompt() -> str:
    """The accountant prompt with today's date: without it a model guesses the date."""
    return f"{ACCOUNTANT_PROMPT}\nToday is {date.today().isoformat()}; use it for «now», «this year», «last month».\n"


def ollama_tools(tools: list[Any]) -> list[dict[str, Any]]:
    """MCP tool definitions in the format of the Ollama chat API."""
    return [
        {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": (tool.description or "").strip(),
                "parameters": simplify_schema(tool.input_schema),
            },
        }
        for tool in tools
    ]


def simplify_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """Small models handle plain schemas better: anyOf with null becomes the type itself,
    titles are dropped."""
    if not isinstance(schema, dict):
        return schema
    result: dict[str, Any] = {}
    for key, value in schema.items():
        if key == "title":
            continue
        if key == "anyOf" and isinstance(value, list):
            options = [v for v in value if v.get("type") != "null"]
            if len(options) == 1:
                result.update(simplify_schema(options[0]))
                continue
        if isinstance(value, dict):
            value = (
                {k: simplify_schema(v) for k, v in value.items()}
                if key == "properties"
                else simplify_schema(value)
            )
        elif isinstance(value, list):
            value = [simplify_schema(v) if isinstance(v, dict) else v for v in value]
        result[key] = value
    if "properties" in result:
        result.setdefault("type", "object")
    return result


def tool_text(result: Any) -> str:
    """The text a tool returned, or its error."""
    parts = []
    for block in result.content or []:
        text = getattr(block, "text", None)
        if text is not None:
            parts.append(text)
    if not parts and result.structured_content is not None:
        parts.append(json.dumps(result.structured_content, ensure_ascii=False))
    text = "\n".join(parts)
    if result.is_error:
        text = "ERROR: " + text
    if len(text) > MAX_TOOL_CHARS:
        text = text[:MAX_TOOL_CHARS] + "\n… (cut; narrow the query with filter, select or top)"
    return text


class Agent:
    def __init__(
        self,
        client: Client,
        http: httpx.AsyncClient,
        model: str,
        ollama_url: str,
        num_ctx: int,
        max_steps: int,
        verbose: bool = True,
    ):
        self.client = client
        self.http = http
        self.model = model
        self.ollama_url = ollama_url
        self.num_ctx = num_ctx
        self.max_steps = max_steps
        self.verbose = verbose
        self.tools: list[dict[str, Any]] = []
        self.messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt()}]

    async def start(self) -> None:
        listed = await self.client.list_tools()
        self.tools = ollama_tools(listed.tools)

    def log(self, text: str) -> None:
        if self.verbose:
            print(f"\033[2m{text}\033[0m", file=sys.stderr, flush=True)

    async def chat(self) -> dict[str, Any]:
        response = await self.http.post(
            f"{self.ollama_url}/api/chat",
            json={
                "model": self.model,
                "messages": self.messages,
                "tools": self.tools,
                "stream": False,
                "options": {"temperature": 0.1, "num_ctx": self.num_ctx},
            },
        )
        if response.status_code == 404 and "not found" in response.text:
            raise RuntimeError(
                f"Ollama has no model {self.model}. Pull it with 'make model' "
                f"or 'ollama pull {self.model}'."
            )
        if response.status_code >= 400:
            raise RuntimeError(f"Ollama error {response.status_code}: {response.text[:500]}")
        return response.json()["message"]

    async def ask(self, question: str) -> str:
        self.messages.append({"role": "user", "content": question})
        for _ in range(self.max_steps):
            message = await self.chat()
            calls = message.get("tool_calls") or []
            self.messages.append(
                {k: v for k, v in message.items() if k in ("role", "content", "tool_calls")}
            )
            if not calls:
                return message.get("content", "").strip()
            for call in calls:
                function = call.get("function", {})
                name = function.get("name", "")
                arguments = function.get("arguments") or {}
                if isinstance(arguments, str):
                    try:
                        arguments = json.loads(arguments)
                    except json.JSONDecodeError:
                        arguments = {}
                self.log(f"→ {name}({json.dumps(arguments, ensure_ascii=False)})")
                try:
                    result = await self.client.call_tool(name, arguments)
                    text = tool_text(result)
                except Exception as exc:  # noqa: BLE001 - the model sees the error and retries
                    text = f"ERROR: {exc}"
                self.log(f"← {text[:300]}{'…' if len(text) > 300 else ''}")
                self.messages.append({"role": "tool", "content": text, "tool_name": name})
        return "(stopped: too many tool calls; ask a narrower question)"


async def run(question: str | None, verbose: bool) -> int:
    s = settings()
    async with Client(s.mcp_url) as client, httpx.AsyncClient(timeout=600) as http:
        agent = Agent(
            client, http, s.ollama_model, s.ollama_url, s.ollama_num_ctx, s.agent_max_steps, verbose
        )
        await agent.start()
        if question:
            print(await agent.ask(question))
            return 0
        print(
            f"1C agent: model {s.ollama_model} at {s.ollama_url}, tools from {s.mcp_url}\n"
            "Ask about the accounting data, e.g. «Какие долги покупателей?». "
            "Empty line or Ctrl+D to quit, /reset to start over.\n"
        )
        while True:
            try:
                line = input("› ").strip()
            except (EOFError, KeyboardInterrupt):
                print()
                return 0
            if not line or line in ("/exit", "/quit"):
                return 0
            if line == "/reset":
                agent.messages = agent.messages[:1]
                print("(context cleared)")
                continue
            try:
                print("\n" + await agent.ask(line) + "\n")
            except Exception as exc:  # noqa: BLE001
                print(f"Error: {exc}\n", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="1C accountant agent on a local Ollama model")
    parser.add_argument("question", nargs="*", help="a question; interactive chat without it")
    parser.add_argument("-q", "--quiet", action="store_true", help="do not show the tool calls")
    args = parser.parse_args(argv)
    question = " ".join(args.question).strip() or None
    try:
        return asyncio.run(run(question, not args.quiet))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001 - a short message instead of a traceback
        print(f"Error: {_root_cause(exc)}", file=sys.stderr)
        return 1


def _root_cause(exc: BaseException) -> BaseException:
    """The first real error inside the exception groups anyio wraps errors in."""
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return exc


if __name__ == "__main__":
    sys.exit(main())
