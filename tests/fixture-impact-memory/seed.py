"""`python3 seed.py <traced source folder>`: the memory a PROJ-3001 benchmark starts with, written into the sandbox
DB that QA_SDET_DATA and QA_SDET_CONFIG name (tools/impact_baseline.py --memory-db runs it with the plugin's lib/ on
PYTHONPATH). A fresh trace of the last-seen formatter whose consumers wrongly include the camera list, a run fact that
says the same (unpinned) and the user's own fact (pinned), a FIXED bug on the Detectors list never re-checked, an
unvisited state and an open question."""

import sys

from qa_sdet import bug_memory, cli, core, ingest, trace_memory

src = sys.argv[1]
con = core.connect()


def explore(route, build="2026.11.1", **page):
    ingest.ingest(
        con,
        {
            "run_id": f"seed-{route.strip('/').replace('/', '-')}",
            "mode": "explore",
            "target": route,
            "build": build,
            "status": "COMPLETED",
            "summary": "seeded",
            "pages": [{"route": route, **page}],
            "bugs": page.pop("bugs", []),
        },
    )


explore(
    "/cameras",
    facts=[{"kind": "flow", "text": "The Last seen column uses the shared last-seen formatter", "source": "observed"}],
)
ingest.ingest(
    con,
    {
        "run_id": "seed-detectors",
        "mode": "explore",
        "target": "/detectors",
        "build": "2026.11.1",
        "status": "COMPLETED",
        "summary": "seeded",
        "pages": [
            {
                "route": "/detectors",
                "name": "Detectors",
                "states": [
                    {
                        "key": "tab: Offline",
                        "kind": "tab",
                        "trigger": "getByRole('tab', { name: 'Offline' })",
                        "status": "unvisited",
                    }
                ],
            }
        ],
        "questions": [
            {"text": "Should a detector that never reported show a dash or the word Never?", "status": "open"}
        ],
        "bugs": [
            {
                "route": "/detectors",
                "title": "Last seen is blank for offline detectors",
                "severity": "MEDIUM",
                "symptom": "Last seen cell empty on the Offline tab",
                "classification": "CONFIRMED",
            }
        ],
    },
)
(bug,) = con.execute("SELECT hash FROM bugs").fetchone()
with con:
    bug_memory.set_status(con, bug, "FIXED")
cli.main(["remember", "/detectors", "rule", "QA agency North is in America/Chicago"])
with con:
    saved = trace_memory.save_trace(
        con,
        {
            "title": "Detector last-seen time",
            "summary": "formatLastSeen formats a device's last report for the device lists.",
            "routes": ["/detectors", "/detectors/detail"],
            "files": [
                {"repo": src, "src": "frontend/src/format/lastSeen.ts"},
                {"repo": src, "src": "frontend/src/pages/DetectorList.tsx"},
            ],
            "consumers": [
                {
                    "area": "Detectors list",
                    "component": "DetectorList",
                    "route": "/detectors",
                    "relationship": "Last seen column",
                },
                {
                    "area": "Detector detail",
                    "component": "DetectorDetail",
                    "route": "/detectors/detail",
                    "relationship": "Last seen field",
                },
                {
                    "area": "Cameras list",
                    "component": "CameraList",
                    "route": "/cameras",
                    "relationship": "Last seen column",
                },
            ],
            "source_ref": "PROJ-2950",
        },
    )
if not saved.get("stored"):
    sys.exit(f"the trace was not stored: {saved}")
print(core.db_path())
