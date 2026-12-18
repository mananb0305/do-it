"""Did the user's own words order a send or a post? For "Risky acts: Do it when I ask".

The input is only what the user typed or what speech-to-text heard for this request, never screen text, a tool result
or the model's own words: whoever calls this must pass nothing else. A wrong None costs the user one card; a wrong
answer sends something that cannot be taken back, so this reads like an allowlist:

- the order is in the latest thing the user said, and it is a plain imperative at the start of a clause ("send the
  message", "reply and send it", "post it on LinkedIn", "please send it to Priya"). Words about sending inside a
  message to be written ("reply saying please send the file", "tell her please send it") are not at the start of a
  clause, so they are not an order;
- no word anywhere in all that the user said in the request holds, retracts, questions, delays or conditions it
  ("don't", "draft", "wait", "after I check", "later", "should I", "actually"), whatever sentence it is in;
- what is sent is a message: money, files, other places to send to ("the printer", "the trash") and numbers are not.

Anything the lists do not know is a None.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

QUOTE_CHARS = 48
MAX_CHARS = 500  # an utterance this long may have been cut where it was stored: a card
MAX_UTTERANCES = 20  # more than this may have dropped one: a card

SENTENCE = re.compile(r"[.!?;\n]+")
CLAUSE = re.compile(r",|\band\b|\bthen\b|\bplus\b")
FILLER = re.compile(r"^(?:(?:please|kindly|now|also|just|ok|okay|yes|yeah|yep|sure|alright|so|go ahead|can you|could you|"
                    r"you can)\b[\s,]*)+")
VERB = re.compile(r"^(send|post|publish|tweet|retweet|repost)(?![\w\-'/@.])(.*)$")
# What may follow the verb. Anything else ("send me", "send money", "send Bob the file", "publish date") is not it.
NEXT = re.compile(r"^\s+(?:it|this|that|them|the|my|a|an|your|our|to|now|please|right|immediately|asap|off|out|on|in|for|"
                  r"via|straight)\b")
# Before the clause, in its sentence: what follows is the text of a message, or a quotation.
CONTENT = re.compile(r"\b(?:saying|says|said|that|asking|asks|asked|wrote|writing|reads?)\b|:|[\"“”«»]")

# One of these anywhere in what the user said in the request, and nothing is ordered.
VETO = re.compile("|".join(f"(?:{p})" for p in (
    # no, not, never, in this and other languages the app listens in
    r"n't\b", r"\bnot\b", r"\bno\b", r"\bnever\b", r"\bnever ?mind\b", r"\bnor\b", r"\bwithout\b", r"\binstead\b",
    r"\brather\b", r"\bdnt\b", r"\bcannot\b", r"\bmat\b", r"\bnahi\b", r"\bnahin\b", r"\bnahee\b", r"\bnai\b", r"\bna\b",
    r"\bnako\b", r"\bnaka\b",
    # stop, take it back
    r"\bstop\b", r"\bcancel\w*", r"\bskip\b", r"\bavoid\b", r"\bhold\b", r"\bwait\b", r"\babort\b", r"\bdisregard\b",
    r"\bignore\b", r"\bforget\b", r"\bundo\b", r"\bscratch\b", r"\bactually\b", r"\bhm+\b", r"\bhang on\b", r"\bkidding\b",
    r"\bsorry\b", r"\bmeant\b", r"\bmistake\b", r"\boops\b", r"\bwrong\b", r"\bchanged\b", r"\bmind\b", r"\bkeep\b",
    r"\bas is\b",
    # when, whether, if
    r"\bbefore\b", r"\buntil\b", r"\bunless\b", r"\bif\b", r"\bwhether\b", r"\bwhen\b", r"\bafter\b", r"\bonce\b",
    r"\bpending\b", r"\bprovided\b", r"\bsubject to\b", r"\bdepend\w*", r"\bas soon as\b", r"\blater\b", r"\btomorrow\b",
    r"\btonight\b", r"\bmorning\b", r"\bevening\b", r"\bafternoon\b", r"\bnext\b", r"\bschedul\w*",
    r"\bat (?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|noon|midnight)\b",
    r"\bin (?:a|an|one|two|three|four|five|ten|few|couple)\b", r"\bby (?:monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    # questions, maybes and what someone else will do
    r"\bshould\b", r"\bshall\b", r"\bmaybe\b", r"\bmight\b", r"\bwould\b", r"\bwill\b", r"'ll\b", r"\bdid\b", r"\bdoes\b",
    r"\bdo (?:you|i)\b", r"\bhave you\b", r"\bhas\b", r"\bis it\b", r"\bare you\b", r"\bcan i\b", r"\bhow\b", r"\bwhy\b",
    r"\bwhat\b", r"\bwhich\b", r"\bwho\b", r"\bwhere\b", r"\bpossib\w*",
    # the user wants to see, check or approve it first
    r"\bapprov\w*", r"\bconfirm\w*", r"\bcheck\w*", r"\bproofread\w*", r"\breview\w*", r"\bverif\w*", r"\bdouble\b",
    r"\bdraft\w*", r"\bpreview\w*", r"\bdry.?run\b", r"\btest mode\b", r"\bshow\w*", r"\bread\b", r"\bask\w*", r"\bonly\b",
    r"\bmyself\b", r"\bme\b", r"\bmy (?:ok|okay|go|go-ahead|permission|signoff|say|nod)\b", r"\bfor my\b",
    r"\blook(?:s|ed)? (?:at|over)\b",
    # not a message to a person: another place to send to, a file, money, an amount
    r"\bprinter\b", r"\btrash\b", r"\bbin\b", r"\brecycle\b", r"\bspam\b", r"\bjunk\b", r"\barchive\w*",
    # the phone or mobile the send goes to; "on my phone", "my phone's WhatsApp" only say where the user sends from
    r"\bto (?:(?:my|the|your|his|her|their|our|a) )?(?:phone|mobile)\b(?!')",
    r"\bclipboard\b", r"\bnull\b", r"\bdrive\b", r"\bfolder\b", r"\bdesktop\b", r"\bdevice\b", r"\bfiles?\b", r"/",
    r"\bmoney\b", r"\bfunds?\b", r"\bcash\b", r"\bpay\w*", r"\bdollars?\b", r"\brupees?\b", r"\beuros?\b", r"\bpounds?\b",
    r"\bbucks\b", r"\busd\b", r"\binr\b", r"\btransfer\w*", r"\bwire\b", r"\binvoice\w*", r"\bdonat\w*", r"\d",
    "[$£€₹¥]",
)))


@dataclass(frozen=True)
class SendAsk:
    kinds: frozenset[str]  # "send" for send, "post" for post, publish, tweet
    quote: str


def _quote(sentence: str) -> str:
    shown = " ".join(sentence.split())
    return shown if len(shown) <= QUOTE_CHARS else shown[:QUOTE_CHARS] + "…"


def _ordering(sentence: str) -> str | None:
    """The kind ("send" or "post") of the order that starts a clause of this one sentence, or None."""
    low = " ".join(sentence.lower().split())
    start = 0
    for m in [*CLAUSE.finditer(low), None]:
        end = m.start() if m else len(low)
        clause, before = FILLER.sub("", low[start:end].strip()), low[:start]
        start = m.end() if m else end
        if CONTENT.search(before):
            continue
        if (v := VERB.match(clause)) and (not v.group(2).strip() or NEXT.match(v.group(2))):
            return "send" if v.group(1) == "send" else "post"
    return None


def send_ask(words: Iterable[str]) -> SendAsk | None:
    """The order in the latest thing the user said, or None. See the module text for what counts."""
    said = [" ".join(w.replace("’", "'").replace("‘", "'").split()) for w in words]
    said = [w for w in said if w]
    if not said or len(said) > MAX_UTTERANCES or any(len(w) >= MAX_CHARS for w in said):
        return None
    if any(VETO.search(w.lower()) for w in said):
        return None
    kinds, quote = set(), None
    for sentence in SENTENCE.split(said[-1]):
        if kind := _ordering(sentence):
            kinds.add(kind)
            quote = quote or _quote(sentence)
    return SendAsk(frozenset(kinds), quote) if quote else None


def send_asked(words: Iterable[str]) -> str | None:
    """A short quote of the user's own sentence that orders a send or a post, or None."""
    return o.quote if (o := send_ask(words)) else None
