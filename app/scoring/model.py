"""TF-IDF (word + char n-grams) + logistic regression routing model (PRD §6 reference baseline).

* `ModelScorer.load(models_dir)` uses the artifact pointed to by `models_dir/current.json` if
  present and loadable, otherwise trains in memory from the fictional seed set (deterministic).
* `ModelScorer.train(examples, models_dir)` trains on seed + analyst examples, evaluates on a
  grouped, stratified held-out split alongside the keyword-only baseline, saves a versioned
  joblib artifact and a JSON model card, and returns a `TrainReport`.

Security note: joblib/pickle artifacts execute code on load. Only artifacts written by this
module into the application's own DATA_DIR are loaded; never point `models_dir` at
user-supplied files.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable, Mapping, Optional

import numpy as np
from threadpoolctl import threadpool_limits

from app.schemas import (ROUTING_TARGETS, ContextWindow, Message, ScoreResult, TrainingExample,
                         TrainReport)
from pydantic import ValidationError

from app.scoring.card import SEED_ROW, ModelCard, ModelPointer, Thresholds
from app.scoring.features import (format_turns, format_window, parse_formatted, plain_text,
                                  window_tokens)
from app.scoring.keywords import KeywordPath

log = logging.getLogger(__name__)

SEED_PATH = Path(__file__).with_name("seed_data.jsonl")
RUBRIC_VERSION = "r1-external-transfer"
RANDOM_STATE = 13
CLASSES = list(ROUTING_TARGETS)
# Default operating thresholds (applied in this order). Tuned on out-of-fold training
# predictions in `train()`; never on the held-out split.
DEFAULT_THRESHOLDS = Thresholds().model_dump()   # plain dict for the hot path in _decide
MIN_PER_CLASS_FOR_CALIBRATION = 12

_SEED_CACHE: dict[str, "ModelScorer"] = {}


# --------------------------------------------------------------------------- data
def load_seed_examples(path: Path = SEED_PATH) -> list[tuple[TrainingExample, str]]:
    """Return (example, group) pairs; group keeps paired/family examples on one side of a split."""
    out: list[tuple[TrainingExample, str]] = []
    with open(path, encoding="utf-8") as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line:
                continue
            try:
                row = SEED_ROW.validate_json(line)
            except ValidationError as exc:  # shipped data: fail loudly with the line number
                raise ValueError(f"{path.name} line {n} is not a valid seed row: "
                                 f"{exc.errors()[0]['loc']} {exc.errors()[0]['msg']}") from None
            text = format_turns([t.model_dump() for t in row.turns], row.missing_before, row.truncated)
            out.append((TrainingExample(text=text, label=row.label, source="seed"), "seed:" + row.group))
    return out


def _group_for(ex: TrainingExample) -> str:
    # Identical (or whitespace-identical) texts share a group so duplicates never straddle the split.
    norm = re.sub(r"\s+", " ", ex.text.strip().lower())
    return "analyst:" + hashlib.sha256(norm.encode()).hexdigest()[:12]


def _data_hash(examples: Iterable[TrainingExample]) -> str:
    h = hashlib.sha256()
    for ex in examples:
        h.update(ex.label.encode())
        h.update(b"\x00")
        h.update(ex.text.encode())
        h.update(b"\x01")
    return h.hexdigest()[:8]


# --------------------------------------------------------------------------- model building
def _build_pipeline(calibrate: bool):
    from sklearn.calibration import CalibratedClassifierCV
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import FeatureUnion, Pipeline
    from sklearn.feature_extraction.text import TfidfVectorizer

    features = FeatureUnion([
        ("word", TfidfVectorizer(analyzer=window_tokens, sublinear_tf=True, min_df=1, lowercase=False)),
        ("char", TfidfVectorizer(analyzer="char_wb", preprocessor=plain_text, ngram_range=(3, 5),
                                 sublinear_tf=True, min_df=2, max_features=30000)),
    ])
    lr = LogisticRegression(C=4.0, class_weight="balanced", solver="newton-cg", max_iter=1000,
                            random_state=RANDOM_STATE)
    clf = CalibratedClassifierCV(lr, method="sigmoid", cv=3, ensemble=False) if calibrate else lr
    return Pipeline([("features", features), ("clf", clf)])


def _can_calibrate(labels: list[str]) -> bool:
    counts = {c: labels.count(c) for c in CLASSES}
    return all(v >= MIN_PER_CLASS_FOR_CALIBRATION for v in counts.values())


def incompleteness(text: str) -> list[str]:
    """Explicit evidence-completeness facts about a formatted window (PRD §4, §6 'missing context')."""
    p = parse_formatted(text)
    out = []
    if p["missing"] or p["gaps"]:
        out.append("missing turn(s)")
    if p["truncated"]:
        out.append("window truncated")
    target = next((t for t in p["turns"] if t["target"]), None)
    if target is not None and not target.get("record"):
        if target["spk"] == "S?":
            out.append("target speaker unknown")
        if target["status"] == "draft":
            out.append("target is a draft")
        elif target["status"] == "unknown":
            out.append("target send status unknown")
    return out


def _decide(probs: Mapping[str, float], thresholds: Mapping[str, float],
            incomplete: Optional[list[str]] = None) -> str:
    """Per-class thresholds: review first (recall-leaning), then missing context, else argmax.
    Completeness rule: when context is incomplete, 'routine' must clear a higher confidence bar,
    otherwise the window routes to insufficient_context (a routine finding needs the context)."""
    if probs.get("needs_review", 0.0) >= thresholds.get("needs_review", 1.1):
        return "needs_review"
    if probs.get("insufficient_context", 0.0) >= thresholds.get("insufficient_context", 1.1):
        return "insufficient_context"
    best = max(CLASSES, key=lambda c: probs.get(c, 0.0))
    if best == "routine" and incomplete and \
            probs.get("routine", 0.0) < thresholds.get("routine_min_if_incomplete", 0.0):
        return "insufficient_context"
    return best


def _per_class_metrics(y_true: list[str], y_pred: list[str]) -> dict:
    from sklearn.metrics import precision_recall_fscore_support

    p, r, f, s = precision_recall_fscore_support(y_true, y_pred, labels=CLASSES, zero_division=0)
    out = {c: {"precision": round(float(p[i]), 3), "recall": round(float(r[i]), 3),
               "f1": round(float(f[i]), 3), "support": int(s[i])} for i, c in enumerate(CLASSES)}
    out["macro_f1"] = round(float(np.mean(f)), 3)
    out["accuracy"] = round(float(np.mean([a == b for a, b in zip(y_true, y_pred)])) if y_true else 0.0, 3)
    out["n"] = len(y_true)
    return out


def keyword_baseline_predict(texts: list[str], keyword_path: Optional[KeywordPath] = None) -> list[str]:
    """Existing-keyword routing: any keyword in any turn -> needs_review, else routine.
    (Keyword routing has no notion of missing context, so it never predicts insufficient_context.)"""
    kp = keyword_path or KeywordPath()
    preds = []
    for t in texts:
        hit = any(kp.match_text(turn["text"]) for turn in parse_formatted(t)["turns"])
        preds.append("needs_review" if hit else "routine")
    return preds


_STOP = {"i", "a", "an", "the", "to", "of", "and", "or", "it", "is", "in", "on", "for", "me", "my", "you",
         "we", "be", "at", "this", "that", "so", "s", "as", "with", "your", "our", "can", "do", "are"}


def _readable(feature: str) -> Optional[str]:
    """Turn a word-analyzer feature into analyst-readable text (None = not worth showing)."""
    if feature.startswith("__"):
        return {
            "__gap__": "missing-turn marker",
            "__truncated__": "window truncated",
            "__unknown_speaker__": "unknown speaker",
            "__draft__": "draft (send status)",
            "__quoted_turn__": "quoted/forwarded turn",
            "__target_short__": "very short target turn",
            "__action__": "action record in window",
        }.get(feature) or (f"action record ({feature[2:-2].replace('_', ' ')})"
                           if feature.startswith("__action_") else None)
    bases = [t.split("_", 1)[1] if t[:2] in ("t_", "q_", "n_") else t for t in feature.split(" ")]
    if all(b in _STOP for b in bases):
        return None
    parts = []
    for tok in feature.split(" "):
        if tok.startswith("__"):
            return None
        if tok.startswith("t_"):
            tok = tok[2:]
        if tok.startswith("q_"):
            parts.append(f"{tok[2:]} (quoted)")
        elif tok.startswith("n_"):
            parts.append(f"{tok[2:]} (negated)")
        else:
            parts.append(tok)
    if feature.startswith("t_"):
        return "'" + " ".join(parts) + "' in target turn"
    return "'" + " ".join(parts) + "'"


# --------------------------------------------------------------------------- scorer
class ModelScorer:
    kind = "tfidf-logreg"

    def __init__(self, pipeline, model_version: str, thresholds=None, card=None):
        self.pipeline = pipeline
        self.model_version = model_version
        th = thresholds.model_dump() if isinstance(thresholds, Thresholds) else dict(thresholds or {})
        self.threshold_model = Thresholds.model_validate({**DEFAULT_THRESHOLDS, **th})
        self.thresholds = self.threshold_model.model_dump()
        self.card: ModelCard = _coerce_card(card, model_version, self.threshold_model)
        self.threshold_version = "t-" + hashlib.sha256(
            json.dumps(self.thresholds, sort_keys=True).encode()).hexdigest()[:6]

    # ---------------------------------------------------------------- load
    @classmethod
    def load(cls, models_dir) -> "ModelScorer":
        """Load the current trained artifact from `models_dir`, else the built-in seed model."""
        if models_dir:
            try:
                d = Path(models_dir)
                pointer = d / "current.json"
                if pointer.is_file():
                    meta = ModelPointer.model_validate_json(pointer.read_text(encoding="utf-8"))
                    art = d / meta.artifact  # validated: a plain file name inside models_dir
                    import joblib

                    bundle = joblib.load(art)
                    return cls(bundle["pipeline"], bundle["model_version"], bundle.get("thresholds"),
                               bundle.get("card"))
            except Exception as exc:  # corrupt/incompatible artifact -> seed model, loudly
                log.warning("could not load trained model from %s (%s); using seed model", models_dir, exc)
        return cls.seed_model()

    @classmethod
    def seed_model(cls) -> "ModelScorer":
        seed = load_seed_examples()
        texts = [e.text for e, _ in seed]
        labels = [e.label for e, _ in seed]
        key = _data_hash(e for e, _ in seed)
        if key in _SEED_CACHE:
            return _SEED_CACHE[key]
        pipe = _build_pipeline(_can_calibrate(labels))
        with threadpool_limits(1):  # tiny problem; BLAS thread fan-out only adds overhead
            pipe.fit(texts, labels)
        version = f"tfidf-lr-seed-{key}"
        card = ModelCard(model_version=version, kind=cls.kind, trained_at=None,
                         training="built-in fictional seed set (in-memory)", n_examples=len(texts),
                         label_counts={c: labels.count(c) for c in CLASSES}, thresholds=Thresholds(),
                         rubric_version=RUBRIC_VERSION, calibrated=_can_calibrate(labels), n_seed=len(texts),
                         n_analyst=0, random_state=RANDOM_STATE,
                         notes=["Synthetic seed data only; no production performance is implied."])
        model = cls(pipe, version, card.thresholds, card)
        _SEED_CACHE[key] = model
        return model

    # ---------------------------------------------------------------- inference
    def _proba(self, texts: list[str]) -> np.ndarray:
        with threadpool_limits(1):
            probs = self.pipeline.predict_proba(texts)
        order = list(self.pipeline.classes_)
        return probs[:, [order.index(c) for c in CLASSES]]

    def score_text(self, text: str, window_id: str = "") -> ScoreResult:
        try:
            p = self._proba([text])[0]
            probs = {c: round(float(p[i]), 4) for i, c in enumerate(CLASSES)}
            gaps = incompleteness(text)
            decision = _decide(probs, self.thresholds, gaps)
            reason = self._reason(text, decision, probs)
            if gaps:
                reason += " Context incomplete: " + ", ".join(gaps) + "."
                if decision == "insufficient_context" and _decide(probs, self.thresholds) == "routine":
                    reason += (f" Routine requires p>={self.thresholds.get('routine_min_if_incomplete', 0):.2f} "
                               "when context is incomplete.")
            return ScoreResult(window_id=window_id, model_version=self.model_version,
                               rubric_version=RUBRIC_VERSION, scores=probs, decision=decision,
                               reason=reason, threshold_version=self.threshold_version, status="ok")
        except Exception as exc:  # never crash the pipeline; route to existing workflow
            log.exception("scoring failed for window %s", window_id)
            return ScoreResult(window_id=window_id, model_version=self.model_version,
                               rubric_version=RUBRIC_VERSION, scores={}, decision="insufficient_context",
                               reason=f"Model scoring error ({type(exc).__name__}); route via existing workflow.",
                               threshold_version=self.threshold_version, status="error")

    def score(self, window: ContextWindow, messages_by_id: Mapping[str, Message]) -> ScoreResult:
        return self.score_text(format_window(window, messages_by_id), window.window_id)

    def _linear_model(self):
        clf = self.pipeline.named_steps["clf"]
        if hasattr(clf, "calibrated_classifiers_"):
            return clf.calibrated_classifiers_[0].estimator
        return clf

    def _reason(self, text: str, decision: str, probs: Mapping[str, float]) -> str:
        """Top contributing word features for the decided class. Describes text, never a person."""
        terms: list[str] = []
        try:
            union = self.pipeline.named_steps["features"]
            word_vec = dict(union.transformer_list)["word"]
            x = word_vec.transform([text])
            lr = self._linear_model()
            cls_idx = list(lr.classes_).index(decision)
            coef = lr.coef_[cls_idx] if lr.coef_.shape[0] > 1 else lr.coef_[0]
            n_word = len(word_vec.vocabulary_)
            names = word_vec.get_feature_names_out()
            row = x.tocoo()
            contrib = [(row.data[k] * coef[row.col[k]], row.col[k]) for k in range(row.nnz) if row.col[k] < n_word]
            contrib.sort(reverse=True)
            for val, j in contrib:
                if val <= 0:
                    break
                r = _readable(names[j])
                if r and r not in terms:
                    terms.append(r)
                if len(terms) >= 4:
                    break
        except Exception:  # explanation is best-effort
            pass
        label = decision.replace("_", " ")
        conf = probs.get(decision, 0.0)
        head = f"Model routes to '{label}' (p={conf:.2f})"
        if conf < 0.5:
            head += ", low confidence"
        return head + (": strongest text signals " + ", ".join(terms) + "." if terms else ".")

    # ---------------------------------------------------------------- training
    @classmethod
    def train(cls, examples: list[TrainingExample], models_dir) -> TrainReport:
        with threadpool_limits(1):
            return cls._train(examples, models_dir)

    @classmethod
    def _train(cls, examples: list[TrainingExample], models_dir) -> TrainReport:
        from sklearn.model_selection import StratifiedGroupKFold, cross_val_predict

        notes: list[str] = []
        seed = load_seed_examples()
        analyst = [e for e in (examples or []) if e.label in CLASSES and (e.text or "").strip()]
        dropped = len(examples or []) - len(analyst)
        if dropped:
            notes.append(f"{dropped} analyst example(s) skipped (unknown label or empty text).")
        # analyst labels supersede seed labels for identical text
        seed_texts = {e.text for e in analyst}
        rows = [(e, g) for e, g in seed if e.text not in seed_texts] + [(e, _group_for(e)) for e in analyst]
        texts = [e.text for e, _ in rows]
        labels = [e.label for e, _ in rows]
        groups = [g for _, g in rows]
        label_counts = {c: labels.count(c) for c in CLASSES}

        # grouped + stratified held-out split (~25%)
        splitter = StratifiedGroupKFold(n_splits=4, shuffle=True, random_state=RANDOM_STATE)
        tr_idx, te_idx = next(splitter.split(texts, labels, groups))
        notes.append("Held-out split: StratifiedGroupKFold (1 of 4 folds), grouped by seed family / "
                     "duplicate text so paired examples never straddle the split. Example timestamps are "
                     "not available in TrainingExample, so a true chronological split is not possible here.")
        x_tr = [texts[i] for i in tr_idx]
        y_tr = [labels[i] for i in tr_idx]
        x_te = [texts[i] for i in te_idx]
        y_te = [labels[i] for i in te_idx]
        if len(set(y_tr)) < 3:
            notes.append("Training split lacks a class; metrics are not meaningful.")

        # threshold tuning on out-of-fold predictions inside the training split only
        thresholds = dict(DEFAULT_THRESHOLDS)
        try:
            inner = StratifiedGroupKFold(n_splits=3, shuffle=True, random_state=RANDOM_STATE)
            g_tr = [groups[i] for i in tr_idx]
            oof = cross_val_predict(_build_pipeline(False), x_tr, y_tr, groups=g_tr, cv=inner,
                                    method="predict_proba")
            classes_sorted = sorted(set(y_tr))
            oof = oof[:, [classes_sorted.index(c) for c in CLASSES]]
            thresholds = _tune_thresholds(oof, y_tr, [incompleteness(t) for t in x_tr])
            notes.append(f"Thresholds tuned on out-of-fold training predictions: {thresholds}.")
        except Exception as exc:
            notes.append(f"Threshold tuning skipped ({type(exc).__name__}); defaults used.")

        calibrate = _can_calibrate(y_tr)
        pipe = _build_pipeline(calibrate)
        pipe.fit(x_tr, y_tr)
        held = cls(pipe, "eval", thresholds)
        probs = held._proba(x_te)
        y_pred = [_decide({c: p[i] for i, c in enumerate(CLASSES)}, thresholds, incompleteness(t))
                  for p, t in zip(probs, x_te)]
        metrics = _per_class_metrics(y_te, y_pred)
        baseline = _per_class_metrics(y_te, keyword_baseline_predict(x_te))
        baseline["description"] = "existing keyword routing: any default keyword -> needs_review, else routine"
        if not calibrate:
            notes.append(f"Probabilities are uncalibrated logistic outputs (fewer than "
                         f"{MIN_PER_CLASS_FOR_CALIBRATION} examples in some class).")
        n_seed = sum(1 for _, g in rows if g.startswith("seed:"))
        if n_seed / max(len(rows), 1) > 0.5:
            notes.append("Majority of examples are synthetic seed data; held-out metrics are optimistic and "
                         "do not estimate production performance.")

        # final model on all data
        final = _build_pipeline(_can_calibrate(labels))
        final.fit(texts, labels)
        trained_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        version = f"tfidf-lr-{trained_at[:10].replace('-', '')}-{_data_hash(e for e, _ in rows)}"
        report = TrainReport(model_version=version, trained_at=trained_at, n_examples=len(rows),
                             label_counts=label_counts, metrics=metrics, baseline_metrics=baseline,
                             notes=notes)
        card = ModelCard(**report.model_dump(), kind=cls.kind, rubric_version=RUBRIC_VERSION,
                         thresholds=Thresholds.model_validate({**DEFAULT_THRESHOLDS, **thresholds}),
                         calibrated=_can_calibrate(labels), n_seed=n_seed, n_analyst=len(rows) - n_seed,
                         held_out_size=len(x_te), random_state=RANDOM_STATE)
        if models_dir:
            _save(models_dir, version, final, thresholds, card)
        return report


def _tune_thresholds(oof: np.ndarray, y: list[str], gaps: list[list[str]]) -> dict:
    """Pick per-class thresholds maximizing F2 for needs_review (recall-leaning) then F1 for
    insufficient_context, on out-of-fold training predictions."""
    from sklearn.metrics import fbeta_score

    grid = [round(x, 2) for x in np.arange(0.2, 0.71, 0.05)]
    best = dict(DEFAULT_THRESHOLDS)
    best_score = -1.0
    for t_nr in grid:
        for t_ic in grid:
            th = {**DEFAULT_THRESHOLDS, "needs_review": float(t_nr), "insufficient_context": float(t_ic)}
            pred = [_decide({c: p[i] for i, c in enumerate(CLASSES)}, th, g) for p, g in zip(oof, gaps)]
            s = (fbeta_score(y, pred, beta=2, labels=["needs_review"], average="macro", zero_division=0)
                 + fbeta_score(y, pred, beta=1, labels=["insufficient_context", "routine"], average="macro",
                               zero_division=0))
            if s > best_score + 1e-9:
                best, best_score = th, s
    return best


def _coerce_card(card, model_version: str, thresholds: Thresholds) -> ModelCard:
    """Accept a ModelCard, a dict from an artifact, or nothing; never fail model loading over the card."""
    if isinstance(card, ModelCard):
        return card
    try:
        return ModelCard.model_validate({"model_version": model_version, "n_examples": 0,
                                         "rubric_version": RUBRIC_VERSION, **(card or {}),
                                         "thresholds": thresholds.model_dump()})
    except ValidationError:
        log.warning("model card for %s does not validate; showing a minimal card", model_version)
        return ModelCard(model_version=model_version, n_examples=0, rubric_version=RUBRIC_VERSION,
                         thresholds=thresholds)


def _save(models_dir, version: str, pipeline, thresholds: dict, card: ModelCard) -> None:
    import joblib

    d = Path(models_dir)
    d.mkdir(parents=True, exist_ok=True)
    art = d / f"model-{version}.joblib"
    # plain JSON-mode dicts in the pickle, so the artifact doesn't depend on pydantic class identity
    joblib.dump({"pipeline": pipeline, "model_version": version, "thresholds": card.thresholds.model_dump(),
                 "card": card.model_dump(mode="json")}, art)
    (d / f"model-{version}.json").write_text(card.model_dump_json(indent=2), encoding="utf-8")
    # previous pointer kept for rollback
    pointer = d / "current.json"
    if pointer.is_file():
        try:
            os.replace(pointer, d / "previous.json")
        except OSError:
            pass
    tmp = d / "current.json.tmp"
    tmp.write_text(ModelPointer(model_version=version, artifact=art.name,
                                card=f"model-{version}.json").model_dump_json(), encoding="utf-8")
    os.replace(tmp, pointer)
