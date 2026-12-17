"""Run the review workflow with invented scores and temporary SQLite storage."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

from .policy import CHANNELS, flagged, flatten_ablation, policy_metrics
from .storage import ReviewRepository


DEMO_POLICY = {"use_flip": True, "delta_threshold": 0.25, "margin_threshold": 0.08}


def channel_rows(event, label, base_score, mask, ablated_scores):
    """Build the equivalent of three synthetic channel-ablation CSV records."""
    for index, (channel, score) in enumerate(zip(CHANNELS, ablated_scores, strict=True)):
        if mask[index] == "0":
            status = "already_missing"
        elif index < 2 and mask[:2].count("1") == 1:
            status = "unsupported_no_ecg_after_ablation"
        else:
            status = "scorable"

        delta = "" if score is None else abs(score - base_score)
        flip = "" if score is None else int((base_score >= 0.5) != (score >= 0.5))
        yield {
            "event": event,
            "record": f"record-{event}",
            "label": label,
            "original_mask": mask,
            "baseline_mean_score": base_score,
            "drop_channel": channel,
            "status": status,
            "ablated_mean_score": "" if score is None else score,
            "abs_score_change": delta,
            "prediction_flip": flip,
        }


def run():
    rows = [
        *channel_rows("demo-a", 1, 0.35, "111", (0.71, 0.38, 0.34)),
        *channel_rows("demo-b", 0, 0.15, "111", (0.20, 0.17, 0.16)),
        *channel_rows("demo-c", 0, 0.47, "101", (None, None, 0.46)),
        *channel_rows("demo-d", 1, 0.12, "111", (0.13, 0.14, 0.12)),
    ]
    features = flatten_ablation(rows, expected_n=4)
    review_queue = [row["event"] for row in features if flagged(row, DEMO_POLICY)]

    metrics = policy_metrics(features, DEMO_POLICY)
    with TemporaryDirectory() as directory:
        db = ReviewRepository(Path(directory) / "reviews.sqlite3")
        saved = db.save("demo-a", "record-demo-a", "검토 중", "판정 보류", "낮음", "합성 예시")
        history = db.history("demo-a", record="record-demo-a")

    print(json.dumps({
        "input": "synthetic scores",
        "review_candidates": review_queue,
        "original_false_negatives": metrics["baseline_fn"],
        "false_negatives_in_review": metrics["fn_reviewed"],
        "saved_review": saved["status"],
        "history_entries": len(history),
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    run()
