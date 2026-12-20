"""Market-specific LightGBM regressors/classifiers. Training and validation never overlap."""

import json
from pathlib import Path

import lightgbm as lgb
import numpy as np

from .replay import replay
from .rules import FEATURES, RULES

DAY = 86400
ARTIFACTS = Path(__file__).resolve().parents[2] / "models"
SCHEMA = list(FEATURES) + list(RULES)
VALIDATION_DAYS = 35
MIN_HISTORY = 300
PROBE_DAYS = 14


def eligible_wallet(w):
    return bool(
        w
        and w["fills"] >= 12
        and w["days"] >= 5
        and w["net_inr"] > 0
        and not w["frozen"]
    )


def matrix(df):
    return np.column_stack(
        [
            df[list(FEATURES)].to_numpy(float),
            *(df.rule.eq(rule).to_numpy(dtype=float) for rule in RULES),
        ]
    )


def split(history, cutoff):
    """Purge positions that had not closed by the next period's start."""
    boundary = cutoff - VALIDATION_DAYS * DAY
    train = history[
        (history.stamp >= boundary - 112 * DAY) & (history.ended < boundary)
    ]
    validation = history[(history.stamp >= boundary) & (history.ended < cutoff)]
    return train, validation


def evidence(df):
    # Demand evidence on multiple India dates and a profit after dropping
    # the largest gain. Correlated signals are still not independent trials.
    table = {}
    for rule, samples in df.groupby("rule"):
        net = samples.net
        days = ((samples.stamp + 19800) // DAY).nunique()
        table[rule] = {
            "n": len(net),
            "days": int(days),
            "mean": round(float(net.mean()), 5),
            "pass": bool(len(net) >= 12 and days >= 5 and net.sum() - net.max() > 0),
        }
    return table


def annotate(df, scorecard):
    allowed = {rule: row["pass"] for rule, row in scorecard.items()}
    df["verified"] = df.rule.map(allowed).eq(True)
    df["selected"] = df.verified & df.screen
    return df


class Ensemble:
    def __init__(self, market, cutoff, trees, card):
        self.market, self.cutoff, self.trees, self.card = market, cutoff, trees, card
        self.wallet = {}

    @property
    def ready(self):
        return eligible_wallet(self.wallet)

    def verify(self, events, cutoff):
        boundary = cutoff - PROBE_DAYS * DAY
        completed = events[events.ended < cutoff]
        prior = completed[
            (completed.stamp >= boundary - VALIDATION_DAYS * DAY)
            & (completed.ended < boundary)
        ]
        probe = completed[completed.stamp >= boundary]
        # A position still unresolved at the cutoff must not disappear from a
        # constrained replay while quicker exits from the same batch survive.
        if self.market == "crypto":
            age = probe.rule.map({name: r.hours * 3600 for name, r in RULES.items()})
            probe = probe[probe.stamp + age < cutoff]
        else:
            session_end = ((probe.stamp + 19800) // DAY) * DAY + 910 * 60 - 19800
            probe = probe[session_end < cutoff]
        self.card = {}
        self.wallet = {}
        if prior.empty or probe.empty:
            return
        checked = self.predict(prior)
        self.card = evidence(checked[checked.screen])
        scored = self.predict(probe)
        eligible = scored[scored.selected].copy()
        eligible["priority"] = eligible.edge
        self.wallet = replay(eligible, self.market, "wallet_check")
        self.wallet["stress_inr"] = replay(eligible, self.market, "wallet_check", True)[
            "net_inr"
        ]

    def predict(self, df):
        x = matrix(df)
        if not np.isfinite(x).all():
            raise ValueError("Incomplete model inputs")
        result = df.copy()
        result["edge"], result["win"] = [
            m.predict(x, num_threads=1) for m in self.trees
        ]
        result["screen"] = (result.edge > 0) & (result.win >= 0.32)
        return annotate(result, self.card)

    @classmethod
    def fit(cls, market, events, cutoff, guard=True):
        as_of = cutoff
        if guard:
            cutoff -= PROBE_DAYS * DAY
        train, validation = split(events, cutoff)
        if (
            len(train) < MIN_HISTORY
            or train.net.gt(0).nunique() < 2
            or validation.empty
        ):
            raise ValueError("Insufficient mature training or verification samples")
        params = {
            "learning_rate": 0.06,
            "num_leaves": 9,
            "min_data_in_leaf": max(40, len(train) // 500),
            "lambda_l2": 5,
            "num_threads": 1,
            "verbosity": -1,
            "seed": 41,
            "deterministic": True,
            "force_col_wise": True,
        }
        x = matrix(train)
        trees = []
        for objective, labels in (
            ("regression", train.net.clip(-5, 5)),
            ("binary", train.net.gt(0).astype(int)),
        ):
            ds = lgb.Dataset(x, label=labels.to_numpy(), feature_name=SCHEMA)
            trees.append(
                lgb.train({**params, "objective": objective}, ds, num_boost_round=48)
            )
        model = cls(market, as_of, trees, {})
        if guard:
            model.verify(events, as_of)
        else:
            v = model.predict(validation)
            model.card = evidence(v[v.screen])
        return model

    def save(self, path):
        payload = {
            "format": 1,
            "market": self.market,
            "cutoff": self.cutoff,
            "features": SCHEMA,
            "wallet": self.wallet,
            "card": self.card,
            "trees": [t.model_to_string() for t in self.trees],
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, separators=(",", ":")) + "\n")
        tmp.replace(path)

    @classmethod
    def load(cls, path, market, now):
        data = json.loads(path.read_text())
        if (
            data["format"] != 1
            or data["features"] != SCHEMA
            or data["market"] != market
            or data["cutoff"] > now
            or len(data["trees"]) != 2
        ):
            raise ValueError("Wrong model version, market or time")
        model = cls(
            market,
            data["cutoff"],
            [lgb.Booster(model_str=v) for v in data["trees"]],
            data["card"],
        )
        model.wallet = data["wallet"]
        return model
