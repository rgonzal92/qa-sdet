"""`qa-mem consumers --down` and `backend_trace.chase` on the chains a real backend takes from an action to the rule
that gates it (a code-first resolver, a minimal-API endpoint, a typed API client, a command sent through a mediator):
each is followed, or said as a gap, never dropped with the chase reading complete."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from test_backend_trace import _write

from support import ROOT, Base

from qa_sdet import backend_trace, consumers


class DownProbeFindings(Base):
    # F1: a resolver or endpoint the chaser can't classify is dropped silently
    def test_f1_code_first_mutation_class_is_a_resolver_or_a_gap(self):
        ws = self.t / "ws_f1"
        _write(
            ws / "gateway",
            "GraphQL/Mutation.cs",
            """
            public class Mutation {
                public async Task<RunProgramPayload> RunDeviceProgramAsync(Guid deviceId, int programNumber)
                    => await Task.FromResult(new RunProgramPayload());
            }
            """,
        )
        res = backend_trace.chase(
            [str(ws)], backend_trace.ChaseQuery(operations={"RunProgramOnDevice": ("runDeviceProgram",)})
        )
        files = [f["file"] for f in res["files"]]
        self.assertTrue(
            "GraphQL/Mutation.cs" in files or res["unresolved"],
            f"resolver dropped and no unresolved spot: {res}",
        )

    def test_f1_minimal_api_endpoint_is_a_controller_or_a_gap(self):
        ws = self.t / "ws_f1b"
        _write(
            ws / "device-service",
            "Program.cs",
            """
            var app = WebApplication.CreateBuilder(args).Build();
            app.MapPost("/api/devices/{deviceId}/commands/run-program", (Guid deviceId) => Results.Ok());
            app.Run();
            """,
        )
        res = backend_trace.chase(
            [str(ws)],
            backend_trace.ChaseQuery(operations={}, endpoints=("POST /api/devices/:id/commands/run-program",)),
        )
        files = [f["file"] for f in res["files"]]
        self.assertTrue("Program.cs" in files or res["unresolved"], f"endpoint dropped silently: {res}")

    # F2: MediatR dispatch and non-suffixed injected types end the chain silently
    def test_f2_mediatr_command_reaches_its_validator(self):
        ws = self.t / "ws_f2"
        svc = ws / "device-service"
        _write(
            svc,
            "Controllers/DeviceCommandsController.cs",
            """
            [Route("api/devices/{deviceId}/commands")]
            public class DeviceCommandsController : ControllerBase {
                private readonly IMediator _mediator;
                public DeviceCommandsController(IMediator mediator) { _mediator = mediator; }
                [HttpPost("run-program")]
                public async Task<IActionResult> RunProgram(Guid deviceId, [FromBody] RunProgramBody body)
                    => Ok(await _mediator.Send(new RunProgramCommand(deviceId, body.ProgramNumber)));
            }
            """,
        )
        _write(
            svc,
            "Validators/RunProgramCommandValidator.cs",
            """
            public class RunProgramCommandValidator : AbstractValidator<RunProgramCommand> {
                public RunProgramCommandValidator(IProgramTableRepository repo) {
                    RuleFor(x => x.ProgramNumber).MustAsync(async (cmd, n, ct) =>
                        (await repo.FindAsync(cmd.DeviceId, n, ct))?.CycleLength > 0);
                }
            }
            """,
        )
        res = backend_trace.chase(
            [str(ws)],
            backend_trace.ChaseQuery(operations={}, endpoints=("POST /api/devices/:id/commands/run-program",)),
        )
        files = [f["file"] for f in res["files"]]
        self.assertIn("Controllers/DeviceCommandsController.cs", files)
        # the controller's own route is the one it serves, no outbound call nothing answers
        self.assertFalse([u for u in res["unresolved"] if "outbound route" in u["text"]], res["unresolved"])
        self.assertTrue(
            "Validators/RunProgramCommandValidator.cs" in files
            or any("RunProgramCommand" in u["text"] for u in res["unresolved"]),
            f"validator of the dispatched command neither reached nor reported: {res}",
        )

    def test_f2_refit_api_interface_is_followed_or_a_gap(self):
        ws = self.t / "ws_f2b"
        gw = ws / "gateway"
        _write(
            gw,
            "Mutations/DeviceProgramMutations.cs",
            """
            [ExtendObjectType(OperationTypeNames.Mutation)]
            public class DeviceProgramMutations {
                public Task<RunProgramPayload> RunDeviceProgramAsync(Guid deviceId, [Service] IDeviceCommandApi api)
                    => api.RunProgram(deviceId);
            }
            """,
        )
        _write(
            gw,
            "Clients/IDeviceCommandApi.cs",
            """
            public interface IDeviceCommandApi {
                [Post("/api/devices/{deviceId}/commands/run-program")]
                Task<RunProgramPayload> RunProgram(Guid deviceId);
            }
            """,
        )
        res = backend_trace.chase(
            [str(ws)], backend_trace.ChaseQuery(operations={"RunProgramOnDevice": ("runDeviceProgram",)})
        )
        files = [f["file"] for f in res["files"]]
        self.assertIn("Mutations/DeviceProgramMutations.cs", files)
        self.assertTrue(
            "Clients/IDeviceCommandApi.cs" in files or any("IDeviceCommandApi" in u["text"] for u in res["unresolved"]),
            f"injected Refit API neither followed nor reported: {res}",
        )

    # F3: a validator entry says nothing about what it checks
    def test_f3_validator_entry_names_the_fields_its_rule_reads(self):
        ws = self.t / "ws_f3"
        _write(
            ws / "device-service",
            "Validators/RunProgramCommandValidator.cs",
            """
            public class RunProgramCommandValidator : AbstractValidator<RunProgramCommand> {
                public RunProgramCommandValidator(IProgramTableRepository repo) {
                    RuleFor(x => x.ProgramNumber).MustAsync(async (cmd, n, ct) =>
                        (await repo.FindAsync(cmd.DeviceId, n, ct))?.CycleLength > 0)
                        .WithMessage("Program has no cycle length configured");
                }
            }
            """,
        )
        res = backend_trace.chase([str(ws)], backend_trace.ChaseQuery(operations={"RunProgramCommand": ()}))
        entry = next(f for f in res["files"] if f["file"] == "Validators/RunProgramCommandValidator.cs")
        self.assertIn("CycleLength", json.dumps(entry), f"validator entry names no rule field: {entry}")

    # F5: an outbound hop that leads nowhere, or a URL built at run time, leaves no unresolved spot
    def test_f5_outbound_route_served_by_no_repo_in_roots_is_a_gap(self):
        ws = self.t / "ws_f5"
        _write(
            ws / "gateway",
            "Clients/DeviceCommandClient.cs",
            """
            public class DeviceCommandClient {
                public Task Run() => _http.PostAsJsonAsync("/api/devices/{deviceId}/commands/run-program", null);
            }
            """,
        )
        res = backend_trace.chase([str(ws)], backend_trace.ChaseQuery(operations={"DeviceCommandClient": ()}))
        self.assertIn("Clients/DeviceCommandClient.cs", [f["file"] for f in res["files"]])
        self.assertTrue(
            any("run-program" in u["text"] for u in res["unresolved"]),
            f"the unserved outbound route is not reported: {res['unresolved']}",
        )

    def test_f5_concatenated_and_prefixed_interpolated_urls_are_dynamic_endpoints(self):
        ws = self.t / "ws_f5b"
        _write(
            ws / "gateway",
            "Clients/DeviceCommandClient.cs",
            """
            public class DeviceCommandClient {
                public Task A(string name) => _http.PostAsJsonAsync(_baseUrl + "/commands/" + name, null);
                public Task B(string name) => _http.PostAsJsonAsync($"{_baseUrl}/commands/{name}", null);
            }
            """,
        )
        res = backend_trace.chase([str(ws)], backend_trace.ChaseQuery(operations={"DeviceCommandClient": ()}))
        # the concatenated URL is a dynamic endpoint; the interpolated one is followed by its path and, served by no
        # file, said as a route nothing answers
        self.assertEqual(
            [u["kind"] for u in res["unresolved"]], ["dynamic-endpoint", "missing-implementation"], res["unresolved"]
        )

    # F6: capability/version signals: alphabetical truncation and a missed version gate
    def test_f6_capability_cap_does_not_drop_supports_flag_silently(self):
        fe = self.t / "web6"
        flags = " ".join(f"device.isFlag{i:02d} &&" for i in range(30))
        _write(
            fe, "src/routes.tsx", "import { D } from './D';\nexport const routes = [{ path: '/d', element: <D /> }];\n"
        )
        _write(
            fe,
            "src/D.tsx",
            f"export function D({{ device }}: any) {{ return ({flags} device.supportsProgramRun) ? 1 : 0; }}\n",
        )
        out = consumers.find_down([], [str(fe)], route="/d", roots=[])
        self.assertTrue(
            "supportsProgramRun" in out["capability_fields"] or "omitted_capability_fields" in out,
            f"supportsProgramRun dropped by the alphabetical cap: {out['capability_fields'][-3:]}",
        )

    def test_f6_firmware_version_comparison_is_a_version_gate(self):
        fe = self.t / "web6b"
        _write(
            fe, "src/routes.tsx", "import { D } from './D';\nexport const routes = [{ path: '/d', element: <D /> }];\n"
        )
        _write(
            fe,
            "src/D.tsx",
            "export function D({ device }: any) {\n"
            "  return compareVersions(device.firmwareVersion, '3.2.0') >= 0 ? <button>Run</button> : null;\n}\n",
        )
        out = consumers.find_down([], [str(fe)], route="/d", roots=[])
        sigs = {s for g in out["local_gates"] for s in g["signals"]}
        self.assertIn("version-schema", sigs, out["local_gates"])

    # F7: who else uses what the rule reads (the page that sets the record up) was never named
    def test_f7_the_files_that_share_what_a_rule_reads_are_listed_with_what_they_serve(self):
        ws = self.t / "ws_f7"
        svc = ws / "device-service"
        _write(
            svc,
            "Controllers/DeviceCommandsController.cs",
            """
            [Route("api/devices/{deviceId}/commands")]
            public class DeviceCommandsController : ControllerBase {
                private readonly IMediator _mediator;
                public DeviceCommandsController(IMediator mediator) { _mediator = mediator; }
                [HttpPost("run-program")]
                public async Task<IActionResult> RunProgram(Guid deviceId, [FromBody] RunProgramBody body)
                    => Ok(await _mediator.Send(new RunProgramCommand(deviceId, body.ProgramNumber)));
            }
            """,
        )
        _write(
            svc,
            "Commands/RunProgramCommandValidator.cs",
            """
            public class RunProgramCommandValidator : AbstractValidator<RunProgramCommand> {
                public RunProgramCommandValidator(IProgramTableRepository programs, ILogger<RunProgramCommandValidator> log) {
                    RuleFor(x => x).MustAsync(async (c, ct) => (await programs.FindAsync(c.ProgramNumber))?.CycleLength > 0);
                }
            }
            """,
        )
        _write(svc, "Data/IProgramTableRepository.cs", "public interface IProgramTableRepository { }")
        _write(
            svc,
            "Data/ProgramTableRepository.cs",
            "public class ProgramTableRepository : IProgramTableRepository { }",
        )
        _write(
            svc,
            "Controllers/ProgramsController.cs",
            """
            [Route("api/[controller]")]
            public class ProgramsController : ControllerBase {
                private readonly IMediator _mediator;
                public ProgramsController(IMediator mediator) { _mediator = mediator; }
                [HttpPut("{deviceId}/{number}")]
                public async Task<IActionResult> Save(Guid deviceId, int number, [FromBody] ProgramBody body)
                    => Ok(await _mediator.Send(new SaveProgramCommand(deviceId, number, body.CycleLength)));
            }
            """,
        )
        _write(
            svc,
            "Programs/SaveProgramHandler.cs",
            """
            public class SaveProgramHandler : IRequestHandler<SaveProgramCommand, bool> {
                private readonly IProgramTableRepository _programs;
                public SaveProgramHandler(IProgramTableRepository programs) { _programs = programs; }
            }
            """,
        )
        _write(
            svc,
            "Reports/ProgramReportController.cs",
            """
            [Route("api/reports/programs")]
            public class ProgramReportController : ControllerBase {
                private readonly IProgramTableRepository _programs;
                public ProgramReportController(IProgramTableRepository programs) { _programs = programs; }
                [HttpGet]
                public IActionResult List() => Ok();
            }
            """,
        )
        res = backend_trace.chase(
            [str(ws)],
            backend_trace.ChaseQuery(operations={}, endpoints=("POST /api/devices/:id/commands/run-program",)),
        )
        shared = {(s["type"], s["read_by"], s["file"], tuple(s["serves"]), s.get("through", "")) for s in res["shared"]}
        self.assertEqual(
            shared,
            {
                (
                    "IProgramTableRepository",
                    "Commands/RunProgramCommandValidator.cs",
                    "Controllers/ProgramsController.cs",
                    ("PUT /api/Programs/{deviceId}/{number}",),
                    "Programs/SaveProgramHandler.cs",
                ),
                (
                    "IProgramTableRepository",
                    "Commands/RunProgramCommandValidator.cs",
                    "Reports/ProgramReportController.cs",
                    ("GET /api/reports/programs",),
                    "",
                ),
            },
            res,
        )

    def test_f7_a_type_too_many_files_name_is_said_as_a_hub_not_listed(self):
        ws = self.t / "ws_f7b"
        svc = ws / "device-service"
        _write(
            svc,
            "Controllers/DeviceCommandsController.cs",
            """
            [Route("api/devices/{deviceId}/commands")]
            public class DeviceCommandsController : ControllerBase {
                private readonly IAuditService _audit;
                public DeviceCommandsController(IAuditService audit) { _audit = audit; }
                [HttpPost("run-program")]
                public IActionResult RunProgram(Guid deviceId) => Ok();
            }
            """,
        )
        for i in range(backend_trace.MAX_SHARED_SCAN + 1):
            _write(
                svc,
                f"Controllers/Area{i}Controller.cs",
                f"""
                [Route("api/area{i}")]
                public class Area{i}Controller : ControllerBase {{
                    public Area{i}Controller(IAuditService audit) {{ }}
                    [HttpGet]
                    public IActionResult List() => Ok();
                }}
                """,
            )
        res = backend_trace.chase(
            [str(ws)],
            backend_trace.ChaseQuery(operations={}, endpoints=("POST /api/devices/:id/commands/run-program",)),
        )
        self.assertEqual(res.get("shared", []), [])
        self.assertIn("shared-hub", [u["kind"] for u in res["unresolved"]], res["unresolved"])

    def test_f7_served_endpoints_are_read_from_aspnet_spring_and_minimal_api(self):
        aspnet = """
            [Route("api/[controller]")]
            public class ZonesController : ControllerBase {
                [HttpGet] public IActionResult List() => Ok();
                [HttpPut("{id}")] public IActionResult Save(int id) => Ok();
                [HttpPost("/api/zone-imports")] public IActionResult Import() => Ok();
            }
        """
        self.assertEqual(
            backend_trace.served(aspnet), ["GET /api/Zones", "PUT /api/Zones/{id}", "POST /api/zone-imports"]
        )
        spring = """
            @RestController
            @RequestMapping("/api/zones")
            public class ZoneController {
                @GetMapping public List<Zone> list() { return null; }
                @PutMapping("/{id}") public Zone save(@PathVariable long id) { return null; }
            }
        """
        self.assertEqual(backend_trace.served(spring), ["GET /api/zones", "PUT /api/zones/{id}"])
        self.assertEqual(
            backend_trace.served('app.MapPost("/api/zones/{id}/run", () => 1);'), ["POST /api/zones/{id}/run"]
        )
        self.assertEqual(
            backend_trace.served('[Get("/api/zones")] Task<Zone> List();'), []
        )  # a typed client calls, serves none

    # F8: a request body whose name ends in none of the usual words never reached its validator
    def test_f8_a_body_marked_as_one_reaches_its_validator_whatever_it_is_called(self):
        ws = self.t / "ws_f8"
        svc = ws / "device-service"
        _write(
            svc,
            "Controllers/ProgramsController.cs",
            """
            [Route("api/devices/{deviceId}/programs")]
            public class ProgramsController : ControllerBase {
                [HttpPut("{number}")]
                public IActionResult Save(Guid deviceId, int number, [FromBody] ProgramRowBody body) => Ok();
                [HttpPost("import")]
                public IActionResult Import([FromBody] string raw) => Ok();
            }
            """,
        )
        _write(
            svc,
            "Programs/ProgramRowValidator.cs",
            """
            public class ProgramRowValidator : AbstractValidator<ProgramRowBody> {
                public ProgramRowValidator() { RuleFor(x => x.CycleLength).InclusiveBetween(0, 255); }
            }
            """,
        )
        res = backend_trace.chase(
            [str(ws)], backend_trace.ChaseQuery(operations={}, endpoints=("PUT /api/devices/:id/programs/:id",))
        )
        rules = {f["file"]: f.get("rules") for f in res["files"]}
        self.assertEqual(rules.get("Programs/ProgramRowValidator.cs"), ["CycleLength"], res)


def _setup_copy(t: Path) -> tuple[Path, Path]:
    """A copy of fixture-impact-setup's app to change: (frontend, backend)."""
    app = t / "setup-app"
    shutil.copytree(ROOT / "tests/fixture-impact-setup/app", app)
    return app / "frontend", app / "backend"


def _edit(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text, (path, old)
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


class OwnChain(Base):
    """#190: a file the page's own chain reaches is in it whichever lead found it first."""

    def test_the_setup_page_stays_related_when_the_dialog_also_calls_an_endpoint_the_validator_names(self):
        fe, be = _setup_copy(self.t)
        # the dialog also lists the device's programs: `programs` is a word the validator names too
        _write(
            fe,
            "src/api/picker.ts",
            "export const listPrograms = (deviceId: string): Promise<{ number: number }[]> =>\n"
            "  fetch(`/api/devices/${deviceId}/programs`).then((r) => r.json());\n",
        )
        dialog = fe / "src/pages/CommandDialog.tsx"
        _edit(
            dialog,
            "import { sendCommand } from '../api/commands';",
            "import { sendCommand } from '../api/commands';\nimport { listPrograms } from '../api/picker';",
        )
        _edit(dialog, "  const run = () =>", "  listPrograms(deviceId);\n  const run = () =>")
        # and the Programs page adds a program
        _edit(
            be / "Programs/ProgramsController.cs",
            '    [HttpPut("{number}")]',
            "    [HttpPost]\n    public async Task<IActionResult> Add(Guid deviceId, [FromBody] ProgramRowBody body)\n"
            '        => Ok(await _programs.SaveAsync(deviceId, 0, body.CycleLength));\n\n    [HttpPut("{number}")]',
        )
        _write(
            fe,
            "src/api/programs-add.ts",
            "export const addProgram = (deviceId: string, cycleLength: number): Promise<void> =>\n"
            "  fetch(`/api/devices/${deviceId}/programs`, { method: 'POST', body: JSON.stringify({ cycleLength }) })"
            ".then(() => undefined);\n",
        )
        table = fe / "src/pages/ProgramTable.tsx"
        _edit(
            table,
            "import { loadPrograms, saveProgram } from '../api/programs';",
            "import { loadPrograms, saveProgram } from '../api/programs';\nimport { addProgram } from '../api/programs-add';",
        )
        _edit(table, "  const save = (", "  const add = () => addProgram(deviceId, 0);\n  const save = (")
        _edit(table, "      <tbody>", "      <tbody onDoubleClick={add}>")

        out = consumers.find_down([], [str(fe)], route="/devices/:id/commands", roots=[str(be)])
        rows = out.get("related_pages", [])
        programs = [r for r in rows if r["route"] == "/devices/:id/programs"]
        self.assertTrue(programs, rows)
        self.assertIn("POST /api/devices/{deviceId}/programs", [r["endpoint"] for r in programs], rows)
        self.assertEqual({os.path.basename(r["read_by"]) for r in rows}, {"RunProgramCommandValidator.cs"}, rows)
        self.assertIn("/devices/:id/schedule", {r["route"] for r in rows}, rows)

    def test_a_file_first_found_by_a_route_word_is_own_when_an_own_file_leads_to_it(self):
        ws = self.t / "ws_own"
        svc = ws / "device-service"
        _write(
            svc,
            "Controllers/CommandsController.cs",
            """
            [Route("api/devices/{deviceId}/commands")]
            public class CommandsController : ControllerBase {
                [HttpPost]
                public IActionResult Send(Guid deviceId, [FromBody] RunProgramCommand body) => Ok();
            }
            """,
        )
        _write(
            svc,
            "Validators/RunProgramCommandValidator.cs",
            """
            public class RunProgramCommandValidator : AbstractValidator<RunProgramCommand> {
                public RunProgramCommandValidator(IProgramTableRepository programs) { }
            }
            """,
        )
        _write(
            svc,
            "Reports/ProgramReportController.cs",
            """
            [Route("api/reports/program-table")]
            public class ProgramReportController : ControllerBase {
                public ProgramReportController(IProgramTableRepository table) { }
                [HttpGet] public IActionResult List() => Ok();
            }
            """,
        )
        query = backend_trace.ChaseQuery(
            operations={}, endpoints=("POST /api/devices/:id/commands", "GET /api/devices/:id/programs")
        )
        res = backend_trace.chase([str(ws)], query)
        validator = next(f for f in res["files"] if f["file"] == "Validators/RunProgramCommandValidator.cs")
        self.assertTrue(str(validator["via"]).startswith("REST endpoint "), validator)  # found first by `programs`
        self.assertEqual(
            {(s["type"], s["read_by"], s["file"]) for s in res.get("shared", [])},
            {
                (
                    "IProgramTableRepository",
                    "Validators/RunProgramCommandValidator.cs",
                    "Reports/ProgramReportController.cs",
                )
            },
            res,
        )


class Served(Base):
    """#193: the endpoints a controller serves, read from the route shapes real controllers use."""

    def test_action_level_routes_with_no_class_route_stand_alone(self):
        text = """
            [ApiController]
            public class ZonesController : ControllerBase {
                [HttpGet][Route("api/zones")]
                public IActionResult List() => Ok();
                [HttpPost][Route("api/zones/import")]
                public IActionResult Import() => Ok();
            }
        """
        self.assertEqual(backend_trace.served(text), ["GET /api/zones", "POST /api/zones/import"])

    def test_the_action_token_is_the_actions_name(self):
        text = """
            [Route("api/[controller]/[action]")]
            public class ZonesController : ControllerBase {
                [HttpGet]
                public IActionResult List() => Ok();
                [HttpPost("{id}")]
                public async Task<ActionResult<List<Zone>>> Import(int id) => Ok();
            }
        """
        self.assertEqual(backend_trace.served(text), ["GET /api/Zones/List", "POST /api/Zones/Import/{id}"])

    def test_a_spring_request_mapping_on_a_method_serves_its_method(self):
        text = """
            @RestController
            @RequestMapping("/api/zones")
            public class ZoneController {
                @RequestMapping(value="/{id}", method=RequestMethod.DELETE)
                public void delete(@PathVariable long id) { }
                @RequestMapping(method = {RequestMethod.PUT, RequestMethod.PATCH}, path = "/{id}/name")
                public void rename(@PathVariable long id, @RequestBody ZoneName body) { }
            }
        """
        self.assertEqual(
            backend_trace.served(text),
            ["DELETE /api/zones/{id}", "PUT /api/zones/{id}/name", "PATCH /api/zones/{id}/name"],
        )

    def test_a_spring_class_with_no_class_mapping_has_no_base(self):
        text = """
            @RestController
            public class ZoneController {
                @RequestMapping("/api/zones/export")
                public byte[] export() { return null; }
                @PostMapping("/api/zones")
                public Zone create(@RequestBody Zone zone) { return zone; }
            }
        """
        self.assertEqual(backend_trace.served(text), ["GET /api/zones/export", "POST /api/zones"])

    def test_each_controller_in_one_file_serves_its_own_routes(self):
        text = """
            [Route("api/zones")]
            public class ZonesController : ControllerBase {
                [HttpGet] public IActionResult List() => Ok();
                public class Filter { public string Name { get; set; } }
                [HttpPut("{id}")] public IActionResult Save(int id) => Ok();
            }

            [Route("api/detectors")]
            public class DetectorsController : ControllerBase {
                [HttpGet("{id}")] public IActionResult Get(int id) => Ok();
            }
        """
        self.assertEqual(
            backend_trace.served(text),
            ["GET /api/zones", "PUT /api/zones/{id}", "GET /api/detectors/{id}"],
        )

    def test_a_versioned_route_serves_its_declared_versions_else_the_default_one(self):
        declared = """
            [ApiVersion("1.0")]
            [ApiVersion("2.1")]
            [Route("api/v{version:apiVersion}/devices/{deviceId}/schedule")]
            public class ScheduleController : ControllerBase {
                [HttpGet] public IActionResult Get(Guid deviceId) => Ok();
            }
        """
        self.assertEqual(
            backend_trace.served(declared),
            ["GET /api/v1/devices/{deviceId}/schedule", "GET /api/v2.1/devices/{deviceId}/schedule"],
        )
        plain = declared.replace('[ApiVersion("1.0")]', "").replace('[ApiVersion("2.1")]', "")
        self.assertEqual(backend_trace.served(plain), ["GET /api/v1/devices/{deviceId}/schedule"])

    def test_a_versioned_schedule_route_keeps_the_schedule_page_related(self):
        fe, be = _setup_copy(self.t)
        _edit(
            be / "Schedule/ScheduleController.cs",
            '[Route("api/devices/{deviceId}/schedule")]',
            '[Route("api/v{version:apiVersion}/devices/{deviceId}/schedule")]',
        )
        _edit(fe / "src/api/schedule.ts", "fetch(`/api/devices/", "fetch(`/api/v1/devices/")
        out = consumers.find_down([], [str(fe)], route="/devices/:id/programs", roots=[str(be)])
        rows = out.get("related_pages", [])
        self.assertIn("/devices/:id/schedule", {r["route"] for r in rows}, rows)


SETUP = ROOT / "tests/fixture-impact-setup/app"
SCHEDULE_API = "frontend/src/api/schedule.ts"
GET_SCHEDULE = "GET /api/devices/{deviceId}/schedule"
TITLE = "export type ScheduleEntry = { time: string; programNumber: number; cycleLength: number };\n\n" + (
    "export const SCHEDULE_TITLE = 'Schedule';\n\n"  # an export above the call that makes none
)
HELPER = TITLE + (  # the call in a helper the file keeps to itself
    "function getJson(deviceId: string) {\n"
    "  return fetch(`/api/devices/${deviceId}/schedule`).then((r) => r.json());\n}\n\n"
    "export const loadSchedule = (deviceId: string): Promise<ScheduleEntry[]> => getJson(deviceId);\n"
)


class RelatedPagesByExport(Base):
    """#191, #192: `consumers --down`'s related pages and endpoints judge a call by the export that makes it: the
    top-level declaration around it, a helper the file keeps to itself followed to the exports that use it, an export
    list and an anonymous default read; a call in a module the page imports counts for the page only through an export
    it uses."""

    def down(self, route="/devices/:id/commands", **edits):
        app = Path(tempfile.mkdtemp(dir=self.t)) / "app"
        shutil.copytree(SETUP, app)
        for rel, text in edits.items():
            (app / rel).write_text(text)
        out = consumers.find_down([], [str(app)], route=route, roots=[str(app)])
        return out, {(r["route"], r["endpoint"]) for r in out.get("related_pages", [])}

    def test_the_fixture_as_it_is(self):
        _, related = self.down()
        self.assertIn(("/devices/:id/schedule", GET_SCHEDULE), related)
        self.assertNotIn("/devices/:id/log", {route for route, _ in related})

    def test_a_call_is_its_exports_whatever_the_shape_of_the_module(self):  # #191
        shapes = {
            "a helper the file keeps to itself": HELPER,
            "an anonymous default": TITLE
            + (
                "export default function (deviceId: string) {\n"
                "  return fetch(`/api/devices/${deviceId}/schedule`).then((r) => r.json());\n}\n"
            ),
            "an export list": TITLE
            + (
                "const loadSchedule = (deviceId: string) =>\n"
                "  fetch(`/api/devices/${deviceId}/schedule`).then((r) => r.json());\n\n"
                "export { loadSchedule };\n"
            ),
        }
        page = (SETUP / "frontend/src/pages/SchedulePage.tsx").read_text()
        default_page = page.replace("import { loadSchedule, ScheduleEntry } from '../api/schedule';",
                                    "import loadSchedule from '../api/schedule';\ntype ScheduleEntry = any;")  # fmt: skip
        for why, api in shapes.items():
            with self.subTest(why):
                edits = {SCHEDULE_API: api}
                if why == "an anonymous default":
                    edits["frontend/src/pages/SchedulePage.tsx"] = default_page
                _, related = self.down(**edits)
                self.assertIn(("/devices/:id/schedule", GET_SCHEDULE), related)

    def test_the_exports_that_make_a_call(self):  # #191
        app = self.t / "owners"
        files = {
            "a.ts": "export const TITLE = 'x';\nclass Api {\n  load() { return fetch('/api/a'); }\n}\n"
            "export default new Api();\n",
            "b.ts": "export const B = 1;\nfetch('/api/b');\n",  # module code: every importer runs it
            "c.ts": "export const C = 1;\nfunction unused() { return fetch('/api/c'); }\n",  # no export calls it
            "d.ts": "export const D = 1;\nmodule.exports.load = () => fetch('/api/d');\n",
        }
        for rel, text in files.items():
            (app / rel).parent.mkdir(parents=True, exist_ok=True)
            (app / rel).write_text(text)
        idx = consumers.Index([str(app)])
        owners = consumers._call_owners(idx)
        got = {idx.show(f): owners(f, pos) for f, _, _, pos in consumers._string_calls_at(idx)}
        self.assertEqual(got, {"a.ts": {"default"}, "b.ts": None, "c.ts": set(), "d.ts": None})

    def test_a_page_importing_another_export_of_the_module_makes_no_call(self):  # #191
        log = (SETUP / "frontend/src/pages/DeviceLog.tsx").read_text()
        log = log.replace("import { loadLog } from '../api/commands';",
                          "import { loadLog } from '../api/commands';\nimport { SCHEDULE_TITLE } from '../api/schedule';")  # fmt: skip
        log = log.replace("<ol aria-label", "<ol title={SCHEDULE_TITLE} aria-label")
        _, related = self.down(**{SCHEDULE_API: HELPER, "frontend/src/pages/DeviceLog.tsx": log})
        self.assertIn(("/devices/:id/schedule", GET_SCHEDULE), related)
        self.assertNotIn(("/devices/:id/log", GET_SCHEDULE), related)

    def test_a_call_in_a_module_the_page_imports_is_judged_by_export(self):  # #192
        copy = "POST /api/devices/{deviceId}/schedule/copy"
        commands = (SETUP / "frontend/src/api/commands.ts").read_text() + (
            "\nexport const copySchedule = (deviceId: string, from: string): Promise<void> =>\n"
            "  fetch(`/api/devices/${deviceId}/schedule/copy`, { method: 'POST', body: from }).then(() => undefined);\n"
        )
        log = (SETUP / "frontend/src/pages/DeviceLog.tsx").read_text()
        log = log.replace("import { loadLog }", "import { copySchedule, loadLog }")
        log = log.replace("return <ol", "copySchedule(deviceId, 'D-2');\n  return <ol")
        controller = (SETUP / "backend/Schedule/ScheduleController.cs").read_text()
        controller = controller.replace(
            "    [HttpGet]",
            '    [HttpPost("copy")]\n    public async Task<IActionResult> Copy(Guid deviceId) => Ok(await '
            "_schedule.ForDeviceAsync(deviceId));\n\n    [HttpGet]",
        )
        out, related = self.down(
            **{
                "frontend/src/api/commands.ts": commands,
                "frontend/src/pages/DeviceLog.tsx": log,
                "backend/Schedule/ScheduleController.cs": controller,
            }
        )
        self.assertNotIn("POST /api/devices/:id/schedule/copy", out["endpoints"])
        self.assertIn("POST /api/devices/:id/commands", out["endpoints"])
        self.assertIn(("/devices/:id/log", copy), related)


if __name__ == "__main__":
    unittest.main()
