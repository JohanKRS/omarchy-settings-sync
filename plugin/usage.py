"""Tokens each turn used, as Codex and Claude report them.

The panel shows how much of a turn's input came from the prompt cache, and the
activity record keeps the counts. Nothing here estimates prices: subscriptions
and API keys bill differently, and the agents' own reports are authoritative."""
from i18n import tr

CODEX_FIELDS = {"input": "inputTokens", "cached": "cachedInputTokens", "output": "outputTokens"}


def claude_turn(usage):
    """Claude's result counts new input, cache writes and cache reads apart; all three are input."""
    if not isinstance(usage, dict):
        return None
    def number(key):
        value = usage.get(key)
        return value if isinstance(value, int) and value > 0 else 0
    read, written = number("cache_read_input_tokens"), number("cache_creation_input_tokens")
    total = number("input_tokens") + read + written
    if not total:
        return None
    return {"input": total, "cached": read, "written": written, "output": number("output_tokens")}


class CodexMeter:
    """Adds up a Codex turn from `thread/tokenUsage/updated`.

    `total` grows over the whole thread and `last` is the latest response, so a
    turn is the growth of `total` between reports. The first report after the
    server starts has nothing to compare with and counts its `last` response."""

    def __init__(self):
        self.previous = None
        self.turn = {}

    def start(self):
        self.turn = {}

    def restart(self):
        """A new server process reports totals of its own."""
        self.previous = None

    @staticmethod
    def counts(values):
        values = values if isinstance(values, dict) else {}
        def number(key):
            value = values.get(key)
            return value if isinstance(value, int) and value > 0 else 0
        return {name: number(key) for name, key in CODEX_FIELDS.items()}

    def update(self, token_usage):
        if not isinstance(token_usage, dict):
            return
        total = self.counts(token_usage.get("total"))
        step = None
        if self.previous is not None:
            step = {name: total[name] - self.previous[name] for name in CODEX_FIELDS}
            if any(value < 0 for value in step.values()):
                step = None
        if step is None:
            step = self.counts(token_usage.get("last"))
        self.previous = total
        for name, value in step.items():
            self.turn[name] = self.turn.get(name, 0) + value

    def review(self):
        """Each automatic approval review is a separate model request."""
        self.turn["reviews"] = self.turn.get("reviews", 0) + 1

    def result(self):
        return dict(self.turn) if self.turn.get("input") else None


def number(value):
    """Digits grouped with a narrow space, which reads the same in every language."""
    return f"{value:,}".replace(",", "\u202f")


def summary(usage):
    """The cache share for the status line, and the counts for its tooltip."""
    if not isinstance(usage, dict) or not usage.get("input"):
        return "", None
    share = round(100 * usage.get("cached", 0) / usage["input"])
    detail = tr('This reply used {input} input tokens ({cached} from the cache) and {output} output tokens.',
                input=number(usage["input"]), cached=number(usage.get("cached", 0)),
                output=number(usage.get("output", 0)))
    if usage.get("reviews"):
        detail += "\n" + tr('Codex reviewed {count} approvals automatically; each review is another model request.',
                            count=usage["reviews"])
    return tr('{percent}% from cache', percent=share), detail
