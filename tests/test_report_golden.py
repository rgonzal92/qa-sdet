"""REPORT.md, the handoff and jira-comment.txt ignore the plan's internal planning fields: a plan rendered with them is
byte-identical to the same plan without them (ADR 0010: the renderer decides; these fields only steer planning). A
ticket's `issue_type` is no such field: it words its Jira comment (test_report_jira)."""

import copy
import json
import shutil

import test_report_sample

from support import GOOD_SPEC, ROOT, RUN_FORM, RUN_LIST, Rendering, good_draft

from qa_sdet import core, report

IMPACT_PLAN = json.loads((ROOT / "tests/fixture-impact/baseline-plan.json").read_text())
IMPACT_PLAN["source_analysis"]["memory_corrections"] = ["Memory said the label shows only on the signals page"]


def enriched(plan):
    """`plan` with every optional internal field the planning stages may write, none of which a reader sees."""
    p = copy.deepcopy(plan)
    for t in p.get("tickets") or []:
        t["defect_analysis"] = {"root_cause": "rounding", "trigger_conditions": ["131"], "sibling_paths": ["/list"]}
        t.setdefault("plan", {})["risks"] = [
            {"id": "R-1", "text": "Wrong limit saved", "severity": "High", "covering_cases": ["TC-1"]}
        ]
    for c in p.get("cases") or []:
        c["risk_ids"] = ["R-1"]
    sa = p.get("source_analysis") or {}
    if sa.get("memory_corrections"):  # structured: the same line, with what memory should mark (ADR 0018)
        sa["memory_corrections"] = [
            {"text": t, "fact_id": 1, "trace_id": 2, "location": "Badge"} for t in sa["memory_corrections"]
        ]
    return p


class InternalFieldsAreInvisible(Rendering):
    folder = test_report_sample.Sample.folder

    def outputs(self, plans):
        h = core.bug_hash("/form", "Speed accepts 131")
        files = {"bugs/BUG-1.md": good_draft(h), "repro/BUG-1.spec.ts": GOOD_SPEC, "evidence/BUG-1.png": b"png",
                 "evidence/TC-2.png": b"png"}  # fmt: skip
        out = {}
        for name, key, runs, extra in (
            ("ran-1", "PROJ-1", [("form", RUN_FORM)], files),
            ("ran-2", "PROJ-2", [("list", RUN_LIST)], {"bugs/BUG-2.md": "# Header misaligned\n"}),
            ("planned", "PROJ-1", [], {}),
            ("impact", "PROJ-1234", [], {}),
        ):
            d, text = self.folder(key, runs, extra, plan=plans[key])
            out[name] = {"REPORT.md": text, "handoff": report.render_handoff(d)}
            out[name].update({f.name: f.read_text() for f in sorted(d.glob("jira-comment*.txt"))})
            shutil.rmtree(d)
        return out

    def test_rendered_outputs_are_byte_identical(self):
        plans = {**test_report_sample.Sample.PLANS, "PROJ-1234": IMPACT_PLAN}
        plain = self.outputs(plans)
        rich = self.outputs({k: enriched(v) for k, v in plans.items()})
        self.assertEqual(sorted(plain), sorted(rich))
        for name in plain:
            self.assertIn("REPORT.md", plain[name])
            for f, text in plain[name].items():
                with self.subTest(folder=name, file=f):
                    self.assertEqual(rich[name][f], text)
