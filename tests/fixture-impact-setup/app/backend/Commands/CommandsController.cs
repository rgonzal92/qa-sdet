using MediatR;
using Microsoft.AspNetCore.Mvc;

namespace Traffic.Devices.Commands;

public record CommandBody(string Command, int? Program);

[Route("api/devices/{deviceId}/commands")]
public class CommandsController : ControllerBase
{
    private readonly IMediator _mediator;

    public CommandsController(IMediator mediator) { _mediator = mediator; }

    [HttpPost]
    public async Task<IActionResult> Send(Guid deviceId, [FromBody] CommandBody body)
        => Ok(await _mediator.Send(new RunProgramCommand(deviceId, body.Program ?? 0)));
}

public record RunProgramCommand(Guid DeviceId, int ProgramNumber) : IRequest<bool>;
