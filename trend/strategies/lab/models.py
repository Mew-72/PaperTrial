"""Market-specific LightGBM regressors/classifiers. Training and validation never overlap."""

import json
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd

from .replay import replay
from .rules import CRYPTO_FEE, FEATURES, MIN_REWARD, POLICY, RULES, STOP, TARGET

DAY = 86400
ARTIFACTS = Path(__file__).resolve().parents[2] / "models"
SCHEMA = list(FEATURES) + list(RULES)
VALIDATION_DAYS = 35
MIN_HISTORY = 300
PROBE_DAYS = 14
WINDOW_DAYS = VALIDATION_DAYS + PROBE_DAYS
# Only decision scores and simulated outcomes, no OHLCV or news inputs.
HISTORY = ["stamp", "ended", "rule", "pair", "stake", "value", "net", "edge"]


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


def policy(market):
    return [POLICY, STOP[market], TARGET[market], MIN_REWARD, CRYPTO_FEE]


class Ensemble:
    def __init__(self, market, cutoff, trees, card):
        self.market, self.cutoff, self.trees, self.card = market, cutoff, trees, card
        self.wallet = {}
        self.history = []

    @property
    def ready(self):
        return eligible_wallet(self.wallet)

    def screened(self, events, cutoff):
        window = events[
            (events.stamp >= cutoff - WINDOW_DAYS * DAY) & (events.ended < cutoff)
        ]
        if window.empty:
            return pd.DataFrame(columns=HISTORY)
        scored = self.predict(window)
        return scored.loc[scored.screen, HISTORY]

    def seed(self, events):
        # Only packaged models carry a short initial review window. It expires
        # naturally as the weekly cutoff advances, and is never used to fit trees.
        self.history = self.screened(events, self.cutoff).values.tolist()

    def verify(self, events, cutoff, *, rolling=False):
        boundary = cutoff - PROBE_DAYS * DAY
        if rolling and self.history:
            previous = pd.DataFrame(self.history, columns=HISTORY)
            if (previous.ended >= self.cutoff).any() or (
                previous.stamp >= self.cutoff
            ).any():
                raise ValueError("Invalid historical review boundary")
            forward = self.screened(events[events.stamp >= self.cutoff], cutoff)
            completed = (
                previous
                if forward.empty
                else pd.concat([previous, forward], ignore_index=True)
            )
        else:
            completed = self.screened(events, cutoff)
        prior = completed[
            (completed.stamp >= boundary - VALIDATION_DAYS * DAY)
            & (completed.ended < boundary)
        ]
        probe = completed[completed.stamp >= boundary]
        # A position still unresolved at the cutoff must not disappear from a
        # constrained replay while quicker exits from the same batch survive.
        if not probe.empty:
            if self.market == "crypto":
                age = probe.rule.map(
                    {name: r.hours * 3600 for name, r in RULES.items()}
                )
                probe = probe[probe.stamp + age < cutoff]
            else:
                session_end = ((probe.stamp + 19800) // DAY) * DAY + 910 * 60 - 19800
                probe = probe[session_end < cutoff]
        self.card = evidence(prior)
        passing = [rule for rule, item in self.card.items() if item["pass"]]
        eligible = probe[probe.rule.isin(passing)].copy()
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
            "format": 2,
            "policy": policy(self.market),
            "market": self.market,
            "cutoff": self.cutoff,
            "features": SCHEMA,
            "history": self.history,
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
            data["format"] != 2
            or market not in TARGET
            or data.get("policy") != policy(market)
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
        model.history = data.get("history", [])
        model.wallet = data["wallet"]
        return model
