"""AI providers beside Claude: anything with an OpenAI-compatible chat API whose models can call tools. The ones
here, and the ones a server's admin adds (AI_ENDPOINTS in .env), e.g. a model on the team's own machine."""
import json
import re
from dataclasses import asdict, dataclass

CLAUDE = "claude"  # works through Claude Code (automation/agent.py); the others through automation/api_agent.py
NAMES = {CLAUDE: "Claude", "openai": "OpenAI", "gemini": "Google Gemini", "xai": "xAI Grok", "deepseek": "DeepSeek",
         "mistral": "Mistral", "groq": "Groq", "openrouter": "OpenRouter"}
BUILT_IN = {"openai": "https://api.openai.com/v1", "gemini": "https://generativelanguage.googleapis.com/v1beta/openai",
            "xai": "https://api.x.ai/v1", "deepseek": "https://api.deepseek.com", "mistral": "https://api.mistral.ai/v1",
            "groq": "https://api.groq.com/openai/v1", "openrouter": "https://openrouter.ai/api/v1"}
URLS = dict(BUILT_IN)  # provider -> its API; the only addresses a developer's key and code are ever sent to
SAYS_COST = ("openrouter",)  # answers with what each request cost
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,99}")
MAX_PRICE = 10_000


@dataclass(frozen=True)
class Options:
    """What an account of another provider works with. Prices: US dollars per million tokens, 0 when not given."""
    model: str = ""
    small_model: str = ""  # rates issues and does the simple ones; "": `model`
    price_in: float = 0
    price_out: float = 0

    @classmethod
    def from_json(cls, text: str) -> "Options":
        try:
            stored = json.loads(text or "{}")
            return cls(str(stored.get("model") or ""), str(stored.get("small_model") or ""),
                       float(stored.get("price_in") or 0), float(stored.get("price_out") or 0))
        except (ValueError, TypeError, AttributeError):
            return cls()

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


NO_OPTIONS = Options()  # a Claude account's


def use(endpoints: dict[str, str]) -> None:
    """The server's own endpoints (Config.ai_endpoints), beside the built-in ones."""
    URLS.clear()
    URLS.update({**endpoints, **BUILT_IN})


def name_of(provider: str) -> str:
    return NAMES.get(provider, provider)


def parse_options(model: str, small_model: str, price_in: str, price_out: str) -> Options:
    """As typed by the developer; raises ValueError with what is wrong."""
    model, small_model = model.strip(), small_model.strip()
    if not MODEL_RE.fullmatch(model):
        raise ValueError("Type the model to work with, as its provider names it in its API")
    if small_model and not MODEL_RE.fullmatch(small_model):
        raise ValueError("The small model: as its provider names it in its API, or empty")
    prices = []
    for text in (price_in.strip(), price_out.strip()):
        if text and not re.fullmatch(r"[0-9]{1,5}(\.[0-9]{1,4})?", text):
            raise ValueError("Prices are US dollars per million tokens, like 2.50, or empty")
        prices.append(float(text or 0))
    if bool(prices[0]) != bool(prices[1]):
        raise ValueError("Give both prices, or neither")
    return Options(model, small_model, *prices)
