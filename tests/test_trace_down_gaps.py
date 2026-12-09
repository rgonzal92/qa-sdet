"""`qa-mem consumers --down` and `backend_trace.chase` on the chains a real backend takes from an action to the rule
that gates it (a code-first resolver, a minimal-API endpoint, a typed API client, a command sent through a mediator):
each is followed, or said as a gap, never dropped with the chase reading complete."""

import json
import unittest

from test_backend_trace import _write

from support import Base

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


if __name__ == "__main__":
    unittest.main()
