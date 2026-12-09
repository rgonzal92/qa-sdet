using Microsoft.AspNetCore.Mvc;

namespace Traffic.Devices.Schedule;

[Route("api/devices/{deviceId}/schedule")]
public class ScheduleController : ControllerBase
{
    private readonly ScheduleService _schedule;

    public ScheduleController(ScheduleService schedule) { _schedule = schedule; }

    [HttpGet]
    public async Task<IActionResult> Get(Guid deviceId) => Ok(await _schedule.ForDeviceAsync(deviceId));
}
