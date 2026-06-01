"""
Eval runner for RND Pharma Chatbot.

Usage:
  # Classifier accuracy only (no API needed):
  cd /opt/rnd_pipeline && python chatbot_run_evals.py --classifier-only

  # Full end-to-end API evals:
  cd /opt/rnd_pipeline && python chatbot_run_evals.py --api http://localhost:8000
"""
import sys, json, time, argparse
from pathlib import Path

sys.path.insert(0, "/opt/rnd_pipeline")

from chatbot_classifier import classify, Intent
from collections import Counter


def run_classifier_evals(questions):
    correct = 0
    wrong   = []
    intent_counts = Counter()

    for q in questions:
        expected = q["intent"]
        got, conf = classify(q["question"])
        intent_counts[expected] += 1
        if got.value == expected:
            correct += 1
        else:
            wrong.append({
                "id":       q["id"],
                "question": q["question"],
                "expected": expected,
                "got":      got.value,
                "conf":     round(conf, 2),
            })

    total = len(questions)
    pct   = correct / total * 100
    print(f"\n{'─'*60}")
    print(f"CLASSIFIER ACCURACY: {correct}/{total}  ({pct:.1f}%)")
    print(f"{'─'*60}")

    print(f"\nBreakdown by intent:")
    for intent, count in sorted(intent_counts.items()):
        correct_for = sum(1 for w in wrong if w["expected"] == intent)
        print(f"  {intent:<15} {count - correct_for}/{count}")

    if wrong:
        print(f"\nMisclassified ({len(wrong)}):")
        for w in wrong:
            print(f"  [{w['id']}] Expected={w['expected']} Got={w['got']} conf={w['conf']}")
            print(f"       Q: {w['question']}")
    else:
        print("\n✓ All questions classified correctly.")
    return pct


def run_api_evals(questions, api_url, session_id="eval-run"):
    import requests
    results = []
    passed  = 0

    print(f"\nRunning {len(questions)} questions against {api_url}...")
    print(f"{'─'*60}")

    for q in questions:
        start = time.time()
        try:
            r = requests.post(f"{api_url}/chat", json={
                "question":   q["question"],
                "session_id": session_id,
                "top_k":      10,
            }, timeout=120)
            elapsed = time.time() - start

            if r.status_code != 200:
                results.append({"id": q["id"], "status": "HTTP_ERROR",
                                 "code": r.status_code, "elapsed": elapsed})
                print(f"  [{q['id']:2d}] ✗  HTTP {r.status_code}  {q['question'][:50]}")
                continue

            resp   = r.json()
            answer = resp.get("answer", "").lower()
            rows   = resp.get("row_count", 0)

            rows_ok = rows > 0 if q.get("expect_rows") else True
            kw_ok   = all(kw.lower() in answer for kw in q.get("expect_contains", []))

            ok = rows_ok and kw_ok
            if ok: passed += 1

            results.append({
                "id":      q["id"],
                "status":  "PASS" if ok else "FAIL",
                "intent":  resp.get("intent"),
                "rows":    rows,
                "elapsed": round(elapsed, 2),
                "answer":  resp.get("answer", "")[:120],
            })
            status_icon = "✓" if ok else "✗"
            print(f"  [{q['id']:2d}] {status_icon}  rows={rows:3d}  "
                  f"{elapsed:.1f}s  {q['question'][:50]}")

        except Exception as e:
            results.append({"id": q["id"], "status": "ERROR", "error": str(e)})
            print(f"  [{q['id']:2d}] ✗  ERROR: {e}")

    total = len(questions)
    print(f"\n{'─'*60}")
    print(f"API EVALS: {passed}/{total} passed ({passed/total*100:.1f}%)")

    # Save results
    out = Path("/opt/rnd_pipeline/logs") / f"eval_{int(time.time())}.json"
    out.parent.mkdir(exist_ok=True)
    with open(out, "w") as f:
        json.dump(results, f, indent=2)
    print(f"Results saved → {out}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="RND Chatbot Eval Runner")
    ap.add_argument("--api", default=None, help="API URL e.g. http://localhost:8000")
    ap.add_argument("--classifier-only", action="store_true",
                    help="Only run classifier accuracy test, skip API calls")
    args = ap.parse_args()

    questions_path = Path("/opt/rnd_pipeline/chatbot_evals.json")
    if not questions_path.exists():
        print(f"ERROR: Eval file not found at {questions_path}")
        sys.exit(1)

    questions = json.load(open(questions_path))
    print(f"Loaded {len(questions)} eval questions.")

    acc = run_classifier_evals(questions)

    if not args.classifier_only and args.api:
        run_api_evals(questions, args.api)
    elif not args.classifier_only:
        print("\nTip: pass --api http://localhost:8000 to run full end-to-end evals")