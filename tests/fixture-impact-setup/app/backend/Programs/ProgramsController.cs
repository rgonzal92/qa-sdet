using Microsoft.AspNetCore.Mvc;

namespace Traffic.Devices.Programs;

[Route("api/devices/{deviceId}/programs")]
public class ProgramsController : ControllerBase
{
    private readonly IProgramTableRepository _programs;

    public ProgramsController(IProgramTableRepository programs) { _programs = programs; }

    [HttpPut("{number}")]
    public async Task<IActionResult> Save(Guid deviceId, int number, [FromBody] ProgramRowBody body)
        => Ok(await _programs.SaveAsync(deviceId, number, body.CycleLength));
}

public interface IProgramTableRepository
{
    Task<ProgramRow?> FindAsync(Guid deviceId, int number);
    Task<IReadOnlyList<ProgramRow>> SaveAsync(Guid deviceId, int number, int cycleLength);
}

public record ProgramRow(int Number, int CycleLength);
