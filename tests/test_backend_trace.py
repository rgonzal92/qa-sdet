"""Multi-hop backend & schema chaser (`qa_sdet.backend_trace`) used by `qa-mem consumers --down`."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from support import Base, cli

from qa_sdet import backend_trace


def _write(base: Path, rel: str, text: str) -> Path:
    p = base / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def _git_init(repo: Path) -> None:
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "t@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Test"], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-q", "-m", "init"], check=True)


class BackendChase(unittest.TestCase):
    """Chases GraphQL resolver -> REST controller -> injected service -> FluentValidation -> capability getter across
    multiple cloned repos under sourceRoots, while skipping secrets and emitting honest unresolved spots."""

    def test_chases_six_hop_csharp_chain_across_three_repos_and_skips_secrets(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "workspace"
            gw = ws / "gateway"
            sched = ws / "scheduling-service"
            inv = ws / "inventory-service"

            # Hop 1 (gateway): GraphQL resolver calls typed REST client
            _write(
                gw,
                "Resolvers/QuickActionResolver.cs",
                """
                [ExtendObjectType(OperationTypeNames.Mutation)]
                public class QuickActionResolver {
                    private readonly ISchedulerClient _client;
                    public QuickActionResolver(ISchedulerClient client) { _client = client; }
                    public Task<Result> ValidateQuickAction(ValidateQuickActionInput input)
                        => _client.ValidateAsync(input);
                }
                """,
            )
            # Hop 2 (gateway): typed REST client hits scheduling-service route
            _write(
                gw,
                "Clients/SchedulerClient.cs",
                """
                public class SchedulerClient : ISchedulerClient {
                    [Post("/api/v1/schedules/validate")]
                    public Task<Result> ValidateAsync(ValidateQuickActionInput input) =>
                        _http.PostAsJsonAsync("/api/v1/schedules/validate", input);
                }
                """,
            )
            # Hop 3 (scheduling-service): REST controller delegates to injected service
            _write(
                sched,
                "Controllers/SchedulesController.cs",
                """
                [Route("api/v1/schedules")]
                public class SchedulesController {
                    private readonly IScheduleService _svc;
                    public SchedulesController(IScheduleService svc) { _svc = svc; }
                    [HttpPost("validate")]
                    public Task<IActionResult> Validate([FromBody] ScheduleValidateRequest req) => _svc.ValidateAsync(req);
                }
                """,
            )
            # Hop 4 (scheduling-service): service invokes validator
            _write(
                sched,
                "Services/ScheduleService.cs",
                """
                public class ScheduleService : IScheduleService {
                    public Task ValidateAsync(ScheduleValidateRequest req) => _validator.ValidateAndThrowAsync(req);
                }
                """,
            )
            # Hop 5 (scheduling-service): FluentValidation checks capability property
            _write(
                sched,
                "Validators/ScheduleValidateRequestValidator.cs",
                """
                public class ScheduleValidateRequestValidator : AbstractValidator<ScheduleValidateRequest> {
                    public ScheduleValidateRequestValidator() {
                        RuleFor(x => x.Target).Must(t => t.SupportsQuickAction);
                    }
                }
                """,
            )
            # Hop 6 (inventory-service): entity computes capability boolean from version >= 5.0
            _write(
                inv,
                "Models/TargetEntity.cs",
                """
                public class TargetEntity {
                    public bool SupportsQuickAction => Version.Parse(SoftwareVersion) >= Version.Parse("5.0");
                }
                """,
            )
            # Secret file matching the same symbol must NEVER be returned
            _write(inv, "appsettings.Production.json", '{"SupportsQuickAction": "secret"}')
            _write(inv, ".env", "SupportsQuickAction=1\n")

            for repo in (gw, sched, inv):
                _git_init(repo)

            res = backend_trace.chase(
                [str(ws)],
                backend_trace.ChaseQuery(
                    operations={"ValidateQuickAction": ("validateQuickAction",)},
                    endpoints=(),
                    capability_fields=(),
                ),
            )
            files = {f["file"]: f for f in res["files"]}
            self.assertIn("Resolvers/QuickActionResolver.cs", files)
            self.assertEqual(files["Resolvers/QuickActionResolver.cs"]["kind"], "resolver")
            self.assertIn("Clients/SchedulerClient.cs", files)
            self.assertIn("Controllers/SchedulesController.cs", files)
            self.assertEqual(files["Controllers/SchedulesController.cs"]["kind"], "controller")
            self.assertIn("Services/ScheduleService.cs", files)
            self.assertIn("Validators/ScheduleValidateRequestValidator.cs", files)
            self.assertEqual(files["Validators/ScheduleValidateRequestValidator.cs"]["kind"], "validator")
            self.assertIn("Models/TargetEntity.cs", files)
            self.assertIn("version-check", files["Models/TargetEntity.cs"]["signals"])
            self.assertIn("capability:SupportsQuickAction", files["Models/TargetEntity.cs"]["signals"])
            # Secrets stay closed
            self.assertNotIn("appsettings.Production.json", files)
            self.assertNotIn(".env", files)

    def test_surfaces_versioned_json_schemas_and_honest_unresolved_spots(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "workspace"
            editor = ws / "config-editor"
            _write(
                editor,
                "schemas/v2.schema.json",
                json.dumps(
                    {
                        "if": {"properties": {"firmwareVersion": {"const": "2.0"}}},
                        "then": {"properties": {"advancedMode": {"type": "boolean"}}},
                    }
                ),
            )
            _write(
                editor,
                "Services/VariantValidator.cs",
                """
                public class VariantValidator {
                    private readonly IExternalDeviceService _ext;
                    public VariantValidator(IExternalDeviceService ext) { _ext = ext; }
                    public bool Check(string firmwareVersion, string dynamicUrl) {
                        var ok = VersionHelper.AtLeast(firmwareVersion, 3, 1);
                        _http.PostAsync(dynamicUrl, null);
                        return ok;
                    }
                }
                """,
            )
            # Non-git folder tests the Python fallback path cleanly too
            res = backend_trace.chase(
                [str(ws)],
                backend_trace.ChaseQuery(
                    operations={},
                    endpoints=(),
                    capability_fields=("firmwareVersion",),
                ),
            )
            files = {f["file"]: f for f in res["files"]}
            self.assertIn("schemas/v2.schema.json", files)
            self.assertEqual(files["schemas/v2.schema.json"]["kind"], "schema")
            self.assertIn("version-schema", files["schemas/v2.schema.json"]["signals"])
            self.assertIn("Services/VariantValidator.cs", files)
            self.assertIn("version-check", files["Services/VariantValidator.cs"]["signals"])
            kinds = {u["kind"] for u in res["unresolved"]}
            self.assertIn("missing-implementation", kinds)
            self.assertIn("dynamic-endpoint", kinds)

    def test_respects_max_files_cap_and_reports_cap_reached(self):
        with tempfile.TemporaryDirectory() as td:
            repo = Path(td) / "svc"
            for i in range(6):
                _write(repo, f"Services/S{i}Service.cs", f"public class S{i}Service {{ /* ValidateQuickAction */ }}")
            res = backend_trace.chase(
                [str(repo)],
                backend_trace.ChaseQuery(operations={"ValidateQuickAction": ()}),
                max_files=3,
            )
            self.assertEqual(len(res["files"]), 3)
            self.assertTrue(res["capped"])
            self.assertTrue(any(u["kind"] == "cap-reached" for u in res["unresolved"]))


class ConsumersDownCli(Base):
    """End-to-end `qa-mem consumers --down` with inline HOC router wrapper and workspace backend chase."""

    def test_down_resolves_inline_hoc_route_wrapper_and_chases_workspace_backend(self):
        fe = self.proj / "traffic-ui"
        ws = self.proj / "workspace"
        be = ws / "traffic-api"

        _write(fe, "package.json", '{"dependencies": {"@apollo/client": "3.0.0", "mobx-react": "7.0.0"}}')
        _write(
            fe,
            "src/routes.tsx",
            """
            import { observer } from 'mobx-react';
            import { DetailPage } from './features/detail/DetailPage';
            const WrappedDetail = observer((props) => <DetailPage {...props} />);
            export const AppRoutes = () => (
              <ProtectedRoute path="/devices/:id" component={WrappedDetail} />
            );
            """,
        )
        _write(
            fe,
            "src/features/detail/DetailPage.tsx",
            """
            import { QuickDialog } from './QuickDialog';
            export function DetailPage() { return <QuickDialog />; }
            """,
        )
        _write(
            fe,
            "src/features/detail/QuickDialog.tsx",
            """
            import { gql } from '@apollo/client';
            const VALIDATE_CMD = gql`mutation ValidateQuickCmd { validateQuickCmd { ok } }`;
            export function QuickDialog({ item }: any) {
              localStorage.getItem('fw');
              return item.supportsQuickCmd ? <button>Send</button> : null;
            }
            """,
        )
        _write(
            be,
            "Resolvers/QuickCmdResolver.cs",
            """
            [ExtendObjectType(OperationTypeNames.Mutation)]
            public class QuickCmdResolver {
                public bool ValidateQuickCmd() => true;
            }
            """,
        )
        _write(
            be,
            "Models/DeviceModel.cs",
            """
            public class DeviceModel {
                public bool SupportsQuickCmd => Version.Parse(SoftwareVersion) >= Version.Parse("4.2");
            }
            """,
        )

        code, out, err = cli(
            "consumers", "--route", "/devices/:id", "--down", "--repo", str(fe), "--workspace", str(ws)
        )
        self.assertEqual(code, 0, err)
        doc = json.loads(out)
        self.assertEqual(doc["mode"], "down")
        self.assertEqual(doc["entry_files"], ["src/features/detail/DetailPage.tsx"])
        comp_files = [c["file"] for c in doc["components"]]
        self.assertIn("src/features/detail/QuickDialog.tsx", comp_files)
        self.assertIn("ValidateQuickCmd", doc["operations"])
        self.assertIn("supportsQuickCmd", doc["capability_fields"])
        gate_sigs = {s for g in doc["local_gates"] for s in g["signals"]}
        self.assertIn("storage-cache", gate_sigs)
        self.assertIn("capability-gate", gate_sigs)
        be_files = {f["file"] for f in doc["backend"]["files"]}
        self.assertIn("Resolvers/QuickCmdResolver.cs", be_files)
        self.assertIn("Models/DeviceModel.cs", be_files)
        self.assertEqual(doc["unresolved"], [])

        # Also works directly from a component identifier seed
        code2, out2, err2 = cli("consumers", "QuickDialog", "--down", "--repo", str(fe), "--workspace", str(ws))
        self.assertEqual(code2, 0, err2)
        doc2 = json.loads(out2)
        self.assertEqual(doc2["entry_files"], ["src/features/detail/QuickDialog.tsx"])
        self.assertIn("ValidateQuickCmd", doc2["operations"])

        # Refuses --save with --down
        code3, _, _ = cli("consumers", "QuickDialog", "--down", "--repo", str(fe), "--save", str(self.rundir("r")))
        self.assertEqual(code3, 2)

    def test_hop1_skips_migrations_tests_and_unrelated_dtos_before_cap(self):
        ws = self.t / "ws_noise"
        noise = ws / "a-unrelated-svc"
        gw = ws / "z-gateway"
        sched = ws / "z-scheduling"
        for d in (noise, gw, sched):
            d.mkdir(parents=True)
        # Migrations, model snapshots, C# test projects, and 30 plain DTOs alphabetically BEFORE z-gateway
        _write(noise, "Migrations/20250101120000_AddQuickCmd.cs", "public class AddQuickCmd { string sendQuickCmd; }\n")
        _write(noise, "Data/AppDbContextModelSnapshot.cs", "// sendQuickCmd snapshot\n")
        _write(noise, "Unrelated.Tests/QuickCmdTests.cs", "public class QuickCmdTests { void SendQuickCmd() {} }\n")
        for i in range(30):
            _write(noise, f"Dtos/Item{i:02d}Dto.cs", f"public record Item{i:02d}Dto(string sendQuickCmd);\n")
        # Real resolver + validator in z-* repos
        _write(
            gw,
            "Resolvers/QuickCmdResolver.cs",
            """
            [ExtendObjectType(OperationTypeNames.Mutation)]
            public class QuickCmdResolver {
                private readonly IQuickCmdClient _client;
                public Task<bool> SendQuickCmd(SendQuickCmdRequest req) => _client.SendAsync("/api/v1/quick/dispatch", req);
            }
            """,
        )
        _write(
            sched,
            "Controllers/QuickDispatchController.cs",
            """
            [Route("api/v1/quick/dispatch")]
            public class QuickDispatchController {
                public Task<bool> Dispatch([FromBody] SendQuickCmdRequest req) => Task.FromResult(true);
            }
            """,
        )
        _write(
            sched,
            "Validators/QuickDispatchValidator.cs",
            """
            public class QuickDispatchValidator : AbstractValidator<SendQuickCmdRequest> {
                public QuickDispatchValidator() { RuleFor(x => x.TargetId).NotEmpty(); }
            }
            """,
        )

        res = backend_trace.chase(
            [str(ws)],
            backend_trace.ChaseQuery(operations={"SendQuickCmd": ("sendQuickCmd",)}),
        )
        files = [f["file"] for f in res["files"]]
        self.assertIn("Resolvers/QuickCmdResolver.cs", files)
        self.assertIn("Controllers/QuickDispatchController.cs", files)
        self.assertIn("Validators/QuickDispatchValidator.cs", files)
        for bad in files:
            self.assertNotIn("Migrations/", bad)
            self.assertNotIn("ModelSnapshot", bad)
            self.assertNotIn(".Tests/", bad)
            self.assertNotIn("Dtos/Item", bad)
        resolver = next(f for f in res["files"] if f["file"] == "Resolvers/QuickCmdResolver.cs")
        self.assertEqual(resolver["matched_term"], "SendQuickCmd")
        self.assertFalse(res["capped"])

    def test_down_skips_date_method_calls_and_unrelated_tier2_validators(self):
        from qa_sdet import consumers

        ws = self.t / "ws_date"
        fe = ws / "fe-app"
        analytics = ws / "analytics-svc"
        _write(
            fe,
            "src/routes.tsx",
            "import { Scheduler } from './Scheduler';\nexport const routes = [{ path: '/scheduler', element: <Scheduler /> }];\n",
        )
        _write(
            fe,
            "src/Scheduler.tsx",
            """
            export function Scheduler({ start, end, device }: any) {
                const bad = end.isAfter(start) || start.isBefore(end) || Object.hasOwnProperty.call(device, 'id');
                return <div>{bad ? 'err' : device.supportsCustomCadence}</div>;
            }
            """,
        )
        _write(
            analytics,
            "Validators/DateRangeValidator.cs",
            """
            public class DateRangeValidator : AbstractValidator<DateRangeRequest> {
                public DateRangeValidator() { RuleFor(x => x.End).Must((r, e) => e.isAfter(r.Start)); }
            }
            """,
        )
        _write(
            analytics,
            "Validators/OtherValidator.cs",
            """
            public class OtherValidator : AbstractValidator<OtherRequest> {
                // mentions supportsCustomCadence in a comment only, no capability getter or version check
                public OtherValidator() { RuleFor(x => x.Id).NotEmpty(); }
            }
            """,
        )

        out = consumers.find_down([], [str(fe)], route="/scheduler", roots=[str(ws)])
        self.assertNotIn("isAfter", out["capability_fields"])
        self.assertNotIn("isBefore", out["capability_fields"])
        self.assertNotIn("hasOwnProperty", out["capability_fields"])
        self.assertIn("supportsCustomCadence", out["capability_fields"])
        self.assertEqual(out["backend"]["files"], [])

    def test_80_chunks_terms_skips_empty_folders_reports_repo_cap_and_missing_roots(self):
        """#80: >24 search terms are batched (none dropped), empty folders don't consume MAX_REPOS, >40 real repos
        set capped+repo-cap, missing --workspace exits 2, missing sourceRoots emits missing-root."""
        # 1. >24 capability props + >24 injected services
        ws = self.t / "ws80_terms"
        svc = ws / "svc"
        _write(svc, "Models/DeviceModel.cs", "public class DeviceModel { public bool SupportsQuickCmd => true; }\n")
        props = tuple([f"allowsFeature{i:02d}" for i in range(14)] + ["supportsQuickCmd"])
        res = backend_trace.chase([str(ws)], backend_trace.ChaseQuery(operations={}, capability_fields=props))
        self.assertIn("Models/DeviceModel.cs", [f["file"] for f in res["files"]])

        ws_inj = self.t / "ws80_inj"
        r = ws_inj / "app"
        fields = "\n".join(f"private readonly ISvc{i:02d}Service _s{i:02d};" for i in range(27))
        _write(
            r, "Controllers/BigController.cs", f'[Route("api/v1/big")]\npublic class BigController {{\n{fields}\n}}\n'
        )
        for i in range(27):
            _write(r, f"Services/Svc{i:02d}Service.cs", f"public class Svc{i:02d}Service : ISvc{i:02d}Service {{}}\n")
        res2 = backend_trace.chase(
            [str(ws_inj)],
            backend_trace.ChaseQuery(operations={}, endpoints=("GET /api/v1/big",)),
            max_files=30,
        )
        found = {f["file"] for f in res2["files"]}
        self.assertIn("Services/Svc26Service.cs", found)
        self.assertFalse(any(u["kind"] == "missing-implementation" for u in res2["unresolved"]))

        # 2. 45 empty folders don't crowd out real repo; 42 real repos report capped + repo-cap
        ws_empty = self.t / "ws80_empty"
        for i in range(45):
            (ws_empty / f"svc{i:02d}").mkdir(parents=True)
        _write(
            ws_empty / "zz-inventory", "Models/Dev.cs", "public class Dev { public bool SupportsQuickCmd => true; }\n"
        )
        res3 = backend_trace.chase(
            [str(ws_empty)],
            backend_trace.ChaseQuery(operations={}, capability_fields=("supportsQuickCmd",)),
        )
        self.assertIn("Models/Dev.cs", [f["file"] for f in res3["files"]])
        self.assertFalse(res3["capped"])

        ws_many = self.t / "ws80_many"
        for i in range(42):
            _write(ws_many / f"r{i:02d}", "Models/X.cs", "public class X {}\n")
        res4 = backend_trace.chase([str(ws_many)], backend_trace.ChaseQuery(operations={"MissingOp": ()}))
        self.assertTrue(res4["capped"])
        self.assertTrue(any(u["kind"] == "repo-cap" for u in res4["unresolved"]))

        # 3. Missing sourceRoots reports missing-root; explicit --workspace exits 2
        gone = str(self.t / "does-not-exist")
        res5 = backend_trace.chase([gone], backend_trace.ChaseQuery(operations={"Op": ()}))
        self.assertTrue(any(u["kind"] == "missing-root" for u in res5["unresolved"]))
        fe = self.t / "fe80"
        _write(fe, "src/App.tsx", "export function App() { return null; }\n")
        code, _, err = cli("consumers", "App", "--down", "--repo", str(fe), "--workspace", gone)
        self.assertEqual(code, 2, err)
        self.assertIn("--workspace", err)

    def test_81_hop2_ranks_controllers_skips_dtos_url_hosts_and_framework_accessors(self):
        """#81: Hop 2+ skips unanchored DTOs, _route_stems drops URL scheme/host, and generic Is*/Has* accessors are ignored."""
        self.assertEqual(
            backend_trace._route_stems("https://partner.example.com/api/v1/devices/status"),
            ["devices/status", "v1/devices", "devices"],
        )
        ws = self.t / "ws81"
        gw = ws / "a-gw"
        billing = ws / "b-billing"
        inv = ws / "z-inventory"
        _write(
            gw,
            "Resolvers/DevResolver.cs",
            """
            [ExtendObjectType(OperationTypeNames.Query)]
            public class DevResolver {
                public Task<string> GetDevStatus() {
                    if (!ModelState.IsValid) return Task.FromResult("");
                    return _http.GetFromJsonAsync("https://partner.example.com/api/v1/devices/{id}/status");
                }
            }
            """,
        )
        for i in range(30):
            _write(
                billing,
                f"Dtos/Item{i:02d}Dto.cs",
                f"// See https://docs.example.com/billing\npublic record Item{i:02d}Dto(string devices);\n",
            )
            _write(billing, f"Forms/Form{i:02d}.cs", f"public class Form{i:02d} {{ public bool IsValid => true; }}\n")
        _write(
            inv,
            "Controllers/DevicesController.cs",
            '[Route("api/v1/devices")]\npublic class DevicesController { [HttpGet("{id}/status")] public void Status() {} }\n',
        )
        res = backend_trace.chase([str(ws)], backend_trace.ChaseQuery(operations={"GetDevStatus": ()}))
        files = [f["file"] for f in res["files"]]
        self.assertIn("Controllers/DevicesController.cs", files)
        self.assertFalse(any("Dtos/Item" in f for f in files), files)
        self.assertFalse(any("Forms/Form" in f for f in files), files)
        self.assertFalse(res["capped"])

    def test_82_csharp_java_patterns_pascal_version_and_short_rest_stems(self):
        """#82: nested Task<ActionResult<T>> DTOs, all constructor params, Java private final + Bean validators,
        PascalCase version properties, and short REST stems (zones, users/roles)."""
        ws = self.t / "ws82"
        cs = ws / "cs-svc"
        _write(
            cs,
            "Controllers/ZonesController.cs",
            """
            [Route("api/zones")]
            public class ZonesController(IScheduleService s, ICapabilityService c, IAuditService a) {
                public async Task<ActionResult<ZoneDto>> Validate(ScheduleValidateRequest request) => null;
            }
            """,
        )
        for name in ("ScheduleService", "CapabilityService", "AuditService"):
            _write(cs, f"Services/{name}.cs", f"public class {name} : I{name} {{}}\n")
        _write(
            cs,
            "Validators/ScheduleValidateRequestValidator.cs",
            "public class ScheduleValidateRequestValidator : AbstractValidator<ScheduleValidateRequest> {}\n",
        )
        _write(cs, "Models/DeviceInfo.cs", "public class DeviceInfo { public string FirmwareVersion { get; set; } }\n")
        # Java Spring @RequiredArgsConstructor + Bean-validated DTO
        jv = ws / "java-svc"
        _write(
            jv,
            "src/UsersController.java",
            """
            @RestController
            public class UsersController {
                private final RoleService roleService;
                @PostMapping("/api/v1/users/{id}/roles")
                public ResponseEntity<Void> assign(@Valid @RequestBody AssignRoleRequest req) { return null; }
            }
            """,
        )
        _write(jv, "src/RoleService.java", "public class RoleService {}\n")
        _write(jv, "src/AssignRoleRequest.java", "public class AssignRoleRequest { @NotNull String role; }\n")

        res = backend_trace.chase(
            [str(ws)],
            backend_trace.ChaseQuery(
                operations={},
                endpoints=("GET /api/zones/{id}", "POST /api/v1/users/{id}/roles"),
                capability_fields=("firmwareVersion",),
            ),
        )
        files = {f["file"] for f in res["files"]}
        for want in (
            "Controllers/ZonesController.cs",
            "Services/ScheduleService.cs",
            "Services/CapabilityService.cs",
            "Services/AuditService.cs",
            "Validators/ScheduleValidateRequestValidator.cs",
            "Models/DeviceInfo.cs",
            "src/UsersController.java",
            "src/RoleService.java",
            "src/AssignRoleRequest.java",
        ):
            self.assertIn(want, files, files)

    def test_83_python_grep_checks_safety_before_reading_files(self):
        """#83: non-git fallback never opens symlinks outside repo, secret symlinks, or files over MAX_FILE_BYTES."""
        from unittest import mock

        ws = self.t / "ws83"
        outside = self.t / "outside83"
        outside.mkdir()
        (outside / "private.txt").write_text("SupportsQuickAction secret")
        svc = ws / "svc"
        _write(
            svc, "Models/TargetEntity.cs", "public class TargetEntity { public bool SupportsQuickAction => true; }\n"
        )
        (svc / "Models/Notes.cs").symlink_to(outside / "private.txt")
        _write(svc, "data/export.json", '{"x": "' + ("a" * 450_000) + '"}')

        opened: list[str] = []
        real_read_bytes = Path.read_bytes

        def spy(p: Path) -> bytes:
            opened.append(str(p))
            return real_read_bytes(p)

        with mock.patch.object(Path, "read_bytes", spy):
            res = backend_trace.chase(
                [str(ws)],
                backend_trace.ChaseQuery(operations={}, capability_fields=("supportsQuickAction",)),
            )
        self.assertEqual([f["file"] for f in res["files"]], ["Models/TargetEntity.cs"])
        self.assertFalse(any("Notes.cs" in p or "export.json" in p for p in opened), opened)

    def test_84_git_grep_finds_non_ascii_and_utf16_and_hop6_capped_only_when_leads_remain(self):
        """#84: git grep handles non-ASCII paths and UTF-16 `.cs` files; hop-6 capped is False without unfollowed leads
        and True with hop-cap unresolved entry when leads remain."""
        ws = self.t / "ws84"
        repo = ws / "svc"
        _write(repo, "Modèles/Entité.cs", "public class Entite { public bool SupportsQuickAction => true; }\n")
        p_utf16 = repo / "Models/Utf16Entity.cs"
        p_utf16.parent.mkdir(parents=True, exist_ok=True)
        p_utf16.write_bytes("public class Utf16Entity { public bool SupportsQuickAction => true; }\n".encode("utf-16"))
        _git_init(repo)

        res = backend_trace.chase(
            [str(ws)],
            backend_trace.ChaseQuery(operations={}, capability_fields=("supportsQuickAction",)),
            max_hops=1,
        )
        files = {f["file"] for f in res["files"]}
        self.assertIn("Modèles/Entité.cs", files)
        self.assertIn("Models/Utf16Entity.cs", files)
        # Neither file has further unfollowed leads -> not capped even at max_hops=1
        self.assertFalse(res["capped"])
        self.assertEqual(res["unresolved"], [])

        # With an unfollowed lead at max_hops=1 -> capped=True + hop-cap entry
        ws2 = self.t / "ws84_hop"
        r2 = ws2 / "svc"
        _write(
            r2,
            "Controllers/A.cs",
            '[Route("api/zones")]\npublic class A { private readonly IBService _b; }\n',
        )
        res2 = backend_trace.chase(
            [str(ws2)], backend_trace.ChaseQuery(operations={}, endpoints=("GET /api/zones",)), max_hops=1
        )
        self.assertTrue(res2["capped"])
        self.assertTrue(any(u["kind"] == "hop-cap" for u in res2["unresolved"]))

    def test_same_repo_terms_are_scoped_per_repo_across_bff_and_downstream_service(self):
        """Same-repo injected service/validator terms searched in bff-api must not suppress matching names in zones-api."""
        ws = self.t / "ws_multi_scope"
        bff = ws / "bff-api"
        zones = ws / "zones-api"

        _write(
            bff,
            "Resolvers/ZonesResolver.cs",
            """
            [ExtendObjectType(OperationTypeNames.Mutation)]
            public class ZonesResolver {
                private readonly IZoneService _svc;
                public ZonesResolver(IZoneService svc) { _svc = svc; }
                public Task<ZoneDto> UpdateZone(ZoneInput input) => _svc.UpdateAsync(input);
            }
            """,
        )
        _write(
            bff,
            "Services/ZoneService.cs",
            """
            public class ZoneService : IZoneService {
                public Task<ZoneDto> UpdateAsync(ZoneInput input) =>
                    _http.PostAsJsonAsync("/api/v1/zones/update", input);
            }
            """,
        )
        _write(
            bff,
            "Validators/ZoneInputValidator.cs",
            "public class ZoneInputValidator : AbstractValidator<ZoneInput> { public ZoneInputValidator() { RuleFor(x => x.Name).NotEmpty(); } }\n",
        )

        _write(
            zones,
            "Controllers/ZonesController.cs",
            """
            [Route("api/v1/zones")]
            public class ZonesController {
                private readonly IZoneService _svc;
                public ZonesController(IZoneService svc) { _svc = svc; }
                [HttpPost("update")]
                public Task<IActionResult> Update([FromBody] ZoneInput input) => _svc.UpdateAsync(input);
            }
            """,
        )
        _write(
            zones,
            "Services/ZoneService.cs",
            "public class ZoneService : IZoneService { public Task<IActionResult> UpdateAsync(ZoneInput input) => null; }\n",
        )
        _write(
            zones,
            "Validators/ZoneInputValidator.cs",
            "public class ZoneInputValidator : AbstractValidator<ZoneInput> { public ZoneInputValidator() { RuleFor(x => x.Limit).LessThanOrEqualTo(130); } }\n",
        )

        res = backend_trace.chase(
            [str(ws)],
            backend_trace.ChaseQuery(operations={"UpdateZone": ("updateZone",)}),
        )
        found = {(Path(f["repo"]).name, f["file"]) for f in res["files"]}
        for want in (
            ("bff-api", "Resolvers/ZonesResolver.cs"),
            ("bff-api", "Services/ZoneService.cs"),
            ("bff-api", "Validators/ZoneInputValidator.cs"),
            ("zones-api", "Controllers/ZonesController.cs"),
            ("zones-api", "Services/ZoneService.cs"),
            ("zones-api", "Validators/ZoneInputValidator.cs"),
        ):
            self.assertIn(want, found, found)


if __name__ == "__main__":
    unittest.main()
