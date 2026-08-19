"""Deterministic offline provider.

This is NOT a model. It is a rule-based stand-in that lets the pipeline run,
be unit-tested, and be demoed end to end with no API key and no spend. Runs
made with it are stamped `provider=simulated` in their metadata and rendered
with a banner in the report, so a simulated score can never be mistaken for a
production quality signal.

It earns its place because it reacts to the *actual content* of the prompt
file: strip the tie-break guidance out of `prompts/*.yaml` and the simulator
starts misrouting ambiguous emails, exactly as a weaker prompt would. That
makes the regression machinery observable without burning tokens.

It is also, deliberately, not perfect on the golden dataset. A stand-in that
scored 100% would make every threshold in the pipeline untestable.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from dataclasses import dataclass

from .base import ChatMessage, LLMProvider, LLMResponse, Purpose

_WORD_RE = re.compile(r"[a-z0-9']+")

_STOPWORDS = frozenset(
    """a an and are as at be been but by can cannot could did do does for from get
    got had has have he her his i if in is it its me my need not of on or our out
    please she so than that the their them then there they this to us was we were
    what when which who will with would you your am pm hi hello hey thanks thank
    regards team support about into over after before still just any one two all
    now some more most other same each every been being also very much many""".split()
)

# Triage keywords. Product-specific by design — a real triage prompt names the
# product's own vocabulary too.
_KEYWORDS: dict[str, tuple[str, ...]] = {
    "billing": (
        "invoice", "invoices", "invoiced", "invoicing", "charge", "charged",
        "charges", "charging", "refund", "refunds", "refunded", "billing",
        "billed", "payment", "payments", "paid", "prepaid", "prorated",
        "proration", "receipt", "receipts", "overcharged", "vat", "discount",
        "discounts", "coupon", "pricing", "price", "cost", "subscription",
        "renewal", "renew", "renewing", "card", "disputing", "dispute",
        "reembolso", "factura", "facturas", "rechnung", "remboursement",
    ),
    "technical": (
        "error", "errors", "crash", "crashes", "crashing", "bug", "500", "503",
        "504", "429", "401", "500s", "503s", "504s", "429s", "timeout",
        "timeouts", "api", "broken", "fails", "failing", "failed", "latency",
        "slow", "sync", "syncing", "upload", "uploads", "uploading", "export",
        "exports", "integration", "webhook", "endpoint", "sdk", "exception",
        "loading", "load", "blank", "freezes", "spins", "rendered", "renders",
        "duplicating", "delivery", "search", "stale", "lag", "reinstalling",
        "utc", "timezone",
    ),
    "account": (
        "password", "pasword", "login", "sign", "signing", "2fa", "mfa", "otp",
        "authenticator", "factor", "username", "credentials", "seat", "seats",
        "permission", "permissions", "access", "deactivate", "deactivated",
        "reactivate", "restore", "sso", "saml", "scim", "okta", "entra",
        "invite", "invited", "inviting", "admin", "owner", "ownership", "role",
        "roles", "locked", "lockout", "verification", "verify", "workspace",
        "workspaces", "member", "members", "membership", "revoke", "gdpr",
        "deletion", "audit", "editor", "viewers", "account", "reset",
    ),
    "general": (
        "newsletter", "unsubscribe", "partnership", "partnerships", "interview",
        "journalist", "publication", "roadmap", "changelog", "beta", "onboarding",
        "training", "sessions", "questionnaire", "soc", "timeline",
        "availability", "evaluating", "vendors", "nonprofit", "spreadsheets",
        "competitor", "compliance", "residency", "feedback",
    ),
}

# Only consulted when the prompt says it handles non-English mail. A prompt
# that never mentions language has no way to reach these.
_NON_ENGLISH_HINTS: dict[str, tuple[str, ...]] = {
    "billing": ("factura", "facturas", "reembolso", "rechnung", "remboursement", "importe"),
    "technical": ("erreur", "fehler", "panne"),
    "account": ("contraseña", "passwort", "connexion"),
}

_CATEGORIES = ("billing", "technical", "account", "general")

_REQUEST_MARKERS = (
    "can you", "could you", "please", "would like", "we need", "i need",
    "is there", "do you", "where", "how do", "what does", "any chance", "?",
)


@dataclass(frozen=True)
class PromptBehaviour:
    """What the simulator can 'read' out of a prompt.

    Each flag corresponds to guidance a real prompt engineer would write. A
    prompt that omits the guidance loses the corresponding capability — which
    is the whole point: it makes prompt edits observable in the scores.
    """

    word_cap: int | None
    handles_ambiguity: bool
    handles_sarcasm: bool
    handles_terse: bool
    handles_multilingual: bool
    wants_specifics: bool

    @classmethod
    def read(cls, system_prompt: str) -> PromptBehaviour:
        p = system_prompt.lower()
        cap: int | None = None
        match = re.search(
            r"(?:at most|no more than|maximum of|under)\s+(\d{1,3})\s+words", p
        )
        if match:
            cap = int(match.group(1))
        return cls(
            word_cap=cap,
            handles_ambiguity=("primary intent" in p or "most specific" in p),
            handles_sarcasm=("sarcas" in p or "tone" in p),
            handles_terse=("too short" in p or "vague" in p or "insufficient" in p),
            handles_multilingual=("language" in p or "non-english" in p),
            wants_specifics=("specific" in p or "third person" in p),
        )


class SimulatedProvider(LLMProvider):
    """Rule-based classifier + reference-based judge. No network, no spend."""

    name = "simulated"

    def __init__(self, *, latency_ms: float = 180.0) -> None:
        self._latency_ms = latency_ms

    async def complete(
        self,
        *,
        model: str,
        messages: list[ChatMessage],
        temperature: float = 0.0,
        max_output_tokens: int = 300,
        json_mode: bool = True,
        purpose: Purpose = "classify",
    ) -> LLMResponse:
        await asyncio.sleep(0)  # stay genuinely async so the runner is exercised
        system = next((m["content"] for m in messages if m["role"] == "system"), "")
        user = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")

        text = self._judge(user) if purpose == "judge" else self._classify(system, user)

        prompt_tokens = sum(_estimate_tokens(m["content"]) for m in messages)
        completion_tokens = _estimate_tokens(text)
        # Latency scales with payload the way a real call would, so the p95
        # column in the report is not a constant.
        latency = self._latency_ms + prompt_tokens * 0.35 + completion_tokens * 1.4
        return LLMResponse(
            text=text,
            model=model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            latency_ms=round(latency, 2),
        )

    async def aclose(self) -> None:
        return None

    # -- classification ---------------------------------------------------

    def _classify(self, system_prompt: str, email: str) -> str:
        behaviour = PromptBehaviour.read(system_prompt)
        return json.dumps(
            {
                "category": self._pick_category(email, behaviour),
                "summary": self._summarise(email, behaviour),
            }
        )

    def _pick_category(self, email: str, behaviour: PromptBehaviour) -> str:
        words = _tokenize(email)
        counts = {
            category: sum(1 for w in words if w in set(keys))
            for category, keys in _KEYWORDS.items()
        }

        if behaviour.handles_multilingual and _looks_non_english(email):
            lowered = email.lower()
            for category, hints in _NON_ENGLISH_HINTS.items():
                counts[category] += sum(1 for h in hints if h in lowered)

        ranked = sorted(
            counts.items(), key=lambda kv: (-kv[1], _CATEGORIES.index(kv[0]))
        )
        best, best_score = ranked[0]
        runner_up, runner_score = ranked[1]

        if best_score == 0:
            return "general"

        # Very short emails carry almost no signal. A prompt that warns about
        # this refuses to guess; one that does not confidently picks the single
        # keyword it happened to see.
        if len(words) <= 6 and behaviour.handles_terse and best_score <= 1:
            return "general"

        # Sarcastic complaints ("great job charging me twice") read as praise
        # to a prompt with no guidance on tone, which files them as feedback.
        if not behaviour.handles_sarcasm and _looks_sarcastic(email):
            return "general"

        # Non-English mail is invisible to English keywords unless the prompt
        # says it handles other languages.
        if not behaviour.handles_multilingual and _looks_non_english(email):
            return "general"

        # The genuinely contested case: an email that is both a bug report and
        # a refund request. Without a tie-break rule the two categories fight
        # and the wrong one wins by accident.
        if best_score == runner_score:
            if behaviour.handles_ambiguity:
                return best
            return runner_up

        return best

    def _summarise(self, email: str, behaviour: PromptBehaviour) -> str:
        sentences = _sentences(email)
        if not sentences:
            return "Customer sent a message with no clear request."

        # Keep the most informative sentences, in their original order. A
        # prompt that asks for specifics gets two; one that does not, gets one.
        budget = 2 if behaviour.wants_specifics else 1
        ranked = sorted(
            range(len(sentences)),
            key=lambda i: -len(_content_words(sentences[i])),
        )[:budget]
        body = " ".join(sentences[i] for i in sorted(ranked)).strip()
        if body[:1].isupper() and not body[:2].isupper():
            body = body[0].lower() + body[1:]  # reads as one sentence, not two

        verb = "asks" if _is_request(email) else "reports"
        words = f"{verb} {body}".split()
        cap = behaviour.word_cap
        if cap is not None:
            words = words[: max(1, cap - 1)]  # 'Customer' counts against the cap
        elif len(words) > 34:
            words = words[:34]

        text = "Customer " + " ".join(words).rstrip(",;:- ")
        return text if text.endswith(".") else text + "."

    # -- judging ----------------------------------------------------------

    def _judge(self, payload: str) -> str:
        """Score a candidate summary against the hand-written reference."""
        try:
            data = json.loads(payload)
        except json.JSONDecodeError:
            return json.dumps({"score": 1, "rationale": "unparseable judge payload"})

        candidate = str(data.get("candidate_summary", ""))
        reference = str(data.get("reference_summary", ""))
        cand_words = _content_words(candidate)
        ref_words = _content_words(reference)

        if not candidate.strip():
            return json.dumps({"score": 1, "rationale": "empty summary"})
        if not ref_words:
            return json.dumps({"score": 3, "rationale": "no reference to compare"})

        coverage = len(cand_words & ref_words) / len(ref_words)
        score = _bucket(coverage)
        if len(cand_words) <= 3:
            score = max(1, score - 1)
        return json.dumps(
            {
                "score": score,
                "rationale": f"covers {len(cand_words & ref_words)}/{len(ref_words)} "
                "reference concepts",
            }
        )


def _bucket(coverage: float) -> int:
    if coverage >= 0.50:
        return 5
    if coverage >= 0.36:
        return 4
    if coverage >= 0.22:
        return 3
    if coverage >= 0.10:
        return 2
    return 1


def _tokenize(text: str) -> list[str]:
    return _WORD_RE.findall(text.lower())


def _content_words(text: str) -> set[str]:
    return {w for w in _tokenize(text) if w not in _STOPWORDS and len(w) > 2}


def _estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _sentences(email: str) -> list[str]:
    body = re.sub(
        r"^\s*(hi|hello|hey|dear)\b[^\n.!?]*[,.!?]?\s*", "", email.strip(), flags=re.I
    )
    parts = [p.strip() for p in re.split(r"(?<=[.!?])\s+|\n+", body) if p.strip()]
    return parts or [body.strip()]


def _is_request(email: str) -> bool:
    lowered = email.lower()
    return any(marker in lowered for marker in _REQUEST_MARKERS)


def _looks_sarcastic(email: str) -> bool:
    lowered = email.lower()
    praise = any(
        w in lowered
        for w in (
            "great job", "wonderful", "fantastic", "love how", "brilliant",
            "amazing work", "well done", "really appreciate",
        )
    )
    complaint = any(
        w in lowered
        for w in ("again", "third time", "twice", "broken", "charged", "never", "failed")
    )
    return praise and complaint


def _looks_non_english(email: str) -> bool:
    markers = (
        "por favor", "gracias", "bonjour", "merci", "danke", "bitte", "grazie",
        "hola", "guten tag", "s'il vous", "facture", "rechnung", "factura",
        "nous aimerions", "hemos", "спасибо",
    )
    lowered = email.lower()
    return any(m in lowered for m in markers)


def prompt_behaviour_digest(system_prompt: str) -> str:
    """Short hash of the behaviour flags — useful when debugging a diff."""
    behaviour = PromptBehaviour.read(system_prompt)
    blob = json.dumps(behaviour.__dict__, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()[:8]
