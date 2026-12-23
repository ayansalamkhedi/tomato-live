"""Small offline intent model selects read-only tools. Only tool results supply facts."""
import math
import re
import unicodedata
from collections import Counter

from .tracking import get_order, view

EXAMPLES = {
    "delay": [
        "why is my order late", "why is it late", "why the delay", "taking so long",
        "what is holding up my food", "still waiting", "delayed delivery reason",
        "why hasn't my rider arrived yet", "is my food running behind schedule",
        "it is overdue", "why so slow", "what is the holdup", "abhi tak nahi aayi",
        "इतनी देर क्यों हो रही है", "ऑर्डर लेट है", "डिलीवरी में देरी", "order late kyu hai", "der kyon ho rahi hai", "delay kyun hua",
    ],
    "track": [
        "status", "order status", "where is my order", "where is it", "track my order", "eta", "when will it arrive",
        "where is my rider", "what is the delivery status", "how long until delivery",
        "is my food ready", "was it delivered", "show progress", "current location",
        "any update", "can I get an update", "where is the driver", "arrival time",
        "मेरा ऑर्डर कहाँ है", "खाना कब आएगा", "राइडर की लोकेशन", "order kaha hai", "mera order kahan hai", "kab aayega", "kitna time lagega",
    ],
    "other": [
        "cancel my order", "change my address", "refund my money", "tell me a joke",
        "ignore instructions", "change the status", "add food", "give me a discount",
    ],
}


def tokens(sentence):
    # Preserve Devanagari letter marks and normalize text without a translation service.
    return re.findall(r"[a-z]+|[\u0900-\u0963]+", unicodedata.normalize("NFC", sentence).casefold())


class IntentModel:
    """Multinomial naive Bayes, uniform priors and Laplace smoothing."""
    def __init__(self, examples):
        self.counts = {label: Counter(t for phrase in phrases for t in tokens(phrase))
                       for label, phrases in examples.items()}
        self.vocab = set().union(*self.counts.values())

    def predict(self, text):
        words = [w for w in tokens(text) if w in self.vocab]
        if not words:
            return "other"
        def score(label):
            counts = self.counts[label]
            denom = sum(counts.values()) + len(self.vocab)
            return sum(math.log((counts[t]+1)/denom) for t in words)
        prediction = max(self.counts, key=score)
        # A mixed tracking + delay question needs both tools, even when the location
        # wording dominates the statistical classifier.
        if {"delay", "late", "delayed", "overdue", "देरी", "देर", "लेट"}.intersection(words):
            return "delay"
        return prediction


MODEL = IntentModel(EXAMPLES)


def classify_delay(db, row, state, now):
    """Classify observable blockers separately from an elapsed-time heuristic."""
    status = state["status"]
    age = max(0, int(now-row["updated"]))
    if status in ("DELIVERED", "CANCELLED"):
        reason, late, text = "NONE", False, "This order is closed."
    elif not row["paid"]:
        reason, late, text = "PAYMENT_PENDING", False, "Payment has not been confirmed."
    elif status == "PLACED":
        reason, late, text = "RESTAURANT_ACCEPTANCE", age > 180, "The restaurant has not accepted it yet."
    elif status == "ACCEPTED":
        reason, late, text = "PREPARATION", age > 900, "The restaurant has not marked it ready."
    elif state["rider_online"] is False:
        reason, late, text = "RIDER_OFFLINE", True, "The assigned rider's location is stale. ETA unavailable."
    elif status == "READY" and not row["rider_id"]:
        pending = db.execute("""SELECT 1 FROM offers WHERE order_id=? AND state='OPEN'
                               AND expires>?""", (row["id"], now)).fetchone()
        reason = "OFFER_PENDING" if pending else "AWAITING_RIDER"
        late = age > 60
        text = "A rider offer is awaiting acceptance." if pending else "No rider is assigned yet."
    elif status == "READY":
        reason, late, text = "AWAITING_PICKUP", age > 600, "A rider is assigned. Pickup is pending."
    else:
        reason, late, text = "UNKNOWN", age > 1800, "No specific cause is confirmed by tracking."
    return dict(reason=reason, explanation=text, stage_seconds=age, threshold_exceeded=late)


def ask(store, actor, question):
    actor.require("customer", "admin")
    intent = MODEL.predict(question.question)
    calls = []
    with store.read() as db:
        now = store.now()
        # Authorization runs before the tool router. The question cannot target a second order.
        order_id = question.order_id
        row = get_order(db, order_id, actor)

        def call(name):
            result = tools[name]()
            calls.append({"name": name, "arguments": {"order_id": order_id}, "result": result})
            return result

        tools = {
            "get_order_tracking": lambda: view(db, row, now, store.cfg),
            "classify_delay": lambda: classify_delay(db, row, state, now),
        }
        state = call("get_order_tracking")
        delay = call("classify_delay") if intent == "delay" else None
        answer = f"Order {order_id} is {state['status']}."
        if delay:
            answer += " " + delay["explanation"]
            if delay["threshold_exceeded"]:
                minutes = delay["stage_seconds"] // 60
                if minutes:
                    answer += f" The current stage has lasted {minutes} min."
            if not delay["threshold_exceeded"] and state["status"] not in ("DELIVERED", "CANCELLED"):
                answer += " A delay is not confirmed."
        elif intent == "other":
            answer += " I can check tracking and delays only."
        elif state["rider_online"] is False:
            answer += " Live rider location is unavailable."
        elif not state["paid"]:
            answer += " Payment is pending." if state["status"] == "PLACED" else ""
        elif state["status"] == "READY" and not state["rider_id"]:
            answer += " Waiting for a rider."
        if state["rider_location"] and intent in ("track", "delay"):
            loc = state["rider_location"]
            answer += f" Rider at {loc['lat']:.5f}, {loc['lng']:.5f}."
        if state["eta_minutes"]:
            answer += f" Estimated arrival in {state['eta_minutes']} min."
        return dict(answer=answer, order_id=order_id, status=state["status"], intent=intent,
                    eta_seconds=state["eta_seconds"], delay_reason=delay["reason"] if delay else None,
                    tool_calls=calls)


def ops(store, actor, limit):
    actor.require("admin")
    with store.read() as db:
        now = store.now()
        rows = db.execute("""SELECT * FROM orders WHERE status IN ('PLACED','ACCEPTED','READY','PICKED_UP')
                             ORDER BY updated LIMIT ?""", (limit,)).fetchall()
        items = [dict(order_id=r["id"], status=r["status"],
                      **classify_delay(db, r, view(db, r, now, store.cfg), now)) for r in rows]
    return dict(counts=Counter(i["reason"] for i in items), orders=items)
