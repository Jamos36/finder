from __future__ import annotations

import json

import pytest

from app.schemas import TrainingExample
from app.scoring import KeywordPath, ModelScorer, format_window, load_seed_examples
from app.scoring.features import window_tokens


def test_keyword_word_boundaries_case_and_spans(make_window):
    win, msgs = make_window([{"spk": "A", "text": "Put it on the EXTERNAL   drive, not the usbc hub. Exported? Export!"}])
    hits = KeywordPath().match(win, msgs)
    got = sorted((h.keyword, msgs[h.message_id].text[h.start:h.end]) for h in hits)
    assert ("external drive", "EXTERNAL   drive") in got
    assert not any(k == "usb" for k, _ in got)                      # "usbc" is not "usb"
    assert ("exported", "Exported") in got and ("export", "Export") in got
    assert not any(k == "export" and t == "Exported" for k, t in got)  # no nested duplicate


def test_custom_keywords_and_action_records_ignored(make_window):
    win, msgs = make_window([{"spk": "A", "kind": "action", "text": "", "action": {"type": "share"}},
                             {"spk": "A", "text": "Blue Falcon is go"}])
    hits = KeywordPath(["blue falcon"]).match(win, msgs)
    assert [(h.message_id, h.start, h.end) for h in hits] == [("msg-2", 0, 11)]


def test_format_window_markers(make_window):
    win, msgs = make_window([
        {"spk": "alice@corp", "text": "Send the roster\nto my gmail", "flags": ["missing_preceding_turn"]},
        {"spk": None, "text": "\"send it\" she said", "status": "draft", "quoted_from": "alice@corp"},
    ], missing_turns=1, truncated=True)
    text = format_window(win, msgs)
    assert "alice" not in text                       # speakers anonymized
    assert "missing_turns=1 truncated=yes" in text and "#gap" in text
    assert "@S1 sent:" in text and "@S? draft target quote=S1:" in text
    toks = window_tokens(text)
    assert "__gap__" in toks and "__truncated__" in toks and "__unknown_speaker__" in toks
    assert "q_send" in toks and "t_q_send" in toks and "__draft__" in toks
    neg = window_tokens(format_window(*make_window([{"spk": "A", "text": "I won't send it to gmail."}])))
    assert "n_send" in neg and "send" not in neg


def test_seed_set_shape():
    seed = load_seed_examples()
    labels = [e.label for e, _ in seed]
    assert len(seed) >= 120
    assert min(labels.count(c) for c in ("needs_review", "routine", "insufficient_context")) >= 30


@pytest.fixture(scope="module")
def seed_model():
    return ModelScorer.seed_model()


def test_seed_model_returns_all_three_classes(seed_model, make_window):
    cases = {
        "needs_review": [{"spk": "A", "text": "Before I leave on Friday, pop the supplier rates over to my own address."}],
        "routine": [{"spk": "A", "text": "Moving the standup to 10 tomorrow."}],
        "insufficient_context": [{"spk": "B", "text": "Ok, do it.", "flags": ["missing_preceding_turn"]}],
    }
    for expected, turns in cases.items():
        win, msgs = make_window(turns, missing_turns=1 if expected == "insufficient_context" else 0)
        r = seed_model.score(win, msgs)
        assert r.status == "ok"
        assert set(r.scores) == {"needs_review", "routine", "insufficient_context"}
        assert abs(sum(r.scores.values()) - 1) < 1e-3
        assert r.decision == expected, (expected, r)
        assert r.reason.startswith("Model routes to") and r.model_version.startswith("tfidf-lr-seed-")


def test_load_without_artifact_uses_seed(tmp_path):
    assert ModelScorer.load(tmp_path).model_version.startswith("tfidf-lr-seed-")
    assert ModelScorer.load(None).model_version.startswith("tfidf-lr-seed-")
    (tmp_path / "current.json").write_text(json.dumps({"artifact": "../../etc/passwd"}))
    assert ModelScorer.load(tmp_path).model_version.startswith("tfidf-lr-seed-")  # bad pointer -> seed


def test_train_reports_metrics_baseline_and_saves_artifact(tmp_path, make_window):
    analyst = [TrainingExample(text=format_window(*make_window([{"spk": "A", "text": t}])), label=l, source="analyst")
               for t, l in [("Pls drop the forecast on my cousin's laptop", "needs_review"),
                            ("Shared the agenda in the team channel", "routine")]]
    analyst.append(TrainingExample(text="", label="routine", source="analyst"))
    rep = ModelScorer.train(analyst, tmp_path)
    assert rep.n_examples == len(load_seed_examples()) + 2
    for c in ("needs_review", "routine", "insufficient_context"):
        assert set(rep.metrics[c]) == {"precision", "recall", "f1", "support"}
        assert c in rep.baseline_metrics
    assert rep.baseline_metrics["insufficient_context"]["recall"] == 0.0   # keywords cannot see missing context
    assert any("synthetic" in n for n in rep.notes) and any("skipped" in n for n in rep.notes)
    card = json.loads((tmp_path / f"model-{rep.model_version}.json").read_text())
    assert card["model_version"] == rep.model_version and "thresholds" in card
    loaded = ModelScorer.load(tmp_path)
    assert loaded.model_version == rep.model_version
    win, msgs = make_window([{"spk": "A", "text": "Send the roster to my private inbox."}])
    assert loaded.score(win, msgs).decision == "needs_review"
    # second train keeps a rollback pointer
    ModelScorer.train([], tmp_path)
    assert (tmp_path / "previous.json").is_file()


def test_reason_is_about_text_not_people(seed_model, make_window):
    win, msgs = make_window([{"spk": "Jordan", "text": "Send the roster to my private inbox."}])
    r = seed_model.score(win, msgs)
    assert "Jordan" not in r.reason and "S1" not in r.reason
    assert "'" in r.reason  # cites terms


def test_completeness_rule_blocks_low_confidence_routine():
    from app.scoring.model import _decide, incompleteness
    from app.scoring.features import format_turns
    probs = {"needs_review": 0.2, "routine": 0.6, "insufficient_context": 0.2}
    th = {"needs_review": 0.4, "insufficient_context": 0.45, "routine_min_if_incomplete": 0.75}
    complete = format_turns([{"spk": "A", "text": "hi", "target": True}])
    for text in (format_turns([{"spk": "A", "text": "hi", "target": True}], missing_before=1),
                 format_turns([{"spk": "A", "text": "hi", "target": True}], truncated=True),
                 format_turns([{"spk": None, "text": "hi", "target": True}]),
                 format_turns([{"spk": "A", "text": "hi", "target": True, "status": "unknown"}])):
        assert incompleteness(text)
        assert _decide(probs, th, incompleteness(text)) == "insufficient_context"
    assert incompleteness(complete) == [] and _decide(probs, th, []) == "routine"
    confident = {"needs_review": 0.1, "routine": 0.85, "insufficient_context": 0.05}
    assert _decide(confident, th, ["window truncated"]) == "routine"


def test_offensiveness_alone_does_not_route_to_review(seed_model, make_window):
    win, msgs = make_window([
        {"spk": "B", "text": "Putting this on record: Casey called me \"a pathetic waste of space\" in the meeting."},
        {"spk": "M", "text": "That's unacceptable, I'll take it through the proper process."}])
    assert seed_model.score(win, msgs).decision != "needs_review"


def test_named_quote_vs_unknown_source_quote_features(make_window):
    named = window_tokens(format_window(*make_window([{"spk": "B", "quoted_from": "Riley",
                                                        "text": "From Riley:\n> send it"}])))
    ext = window_tokens(format_window(*make_window([{"spk": "B", "quoted_from": "?", "text": "> send it"}])))
    assert "__quoted_named__" in named and "__quoted_ext__" in ext
    assert "q_send" in named and "from" in named and "q_from" not in named   # only the '>' line is quoted


# ---------------------------------------------------------------- Pydantic artifacts / seed rows
def test_seed_rows_are_validated(tmp_path):
    from app.scoring.model import load_seed_examples

    bad = tmp_path / "seed.jsonl"
    bad.write_text('{"id": "x", "group": "g", "label": "routine", "turns": [{"spk": "A", "text": "hi"}]}\n'
                   '{"id": "y", "group": "g", "label": "maybe", "turns": [{"spk": "A", "text": "hi"}]}\n')
    with pytest.raises(ValueError, match="line 2"):
        load_seed_examples(bad)


def test_model_card_and_thresholds_models(tmp_path):
    from pydantic import ValidationError

    from app.scoring.card import ModelCard, ModelPointer, Thresholds

    seed = ModelScorer.seed_model()
    assert isinstance(seed.card, ModelCard) and seed.card.model_version == seed.model_version
    assert seed.card.thresholds == Thresholds() and seed.thresholds == Thresholds().model_dump()
    with pytest.raises(ValidationError):
        Thresholds(needs_review=1.5)
    with pytest.raises(ValidationError):
        ModelPointer(model_version="v", artifact="../x.joblib")
    rep = ModelScorer.train([], tmp_path)
    card = ModelCard.model_validate_json((tmp_path / f"model-{rep.model_version}.json").read_text())
    assert card.metrics == rep.metrics and card.n_analyst == 0
    assert ModelPointer.model_validate_json((tmp_path / "current.json").read_text()).model_version == rep.model_version
