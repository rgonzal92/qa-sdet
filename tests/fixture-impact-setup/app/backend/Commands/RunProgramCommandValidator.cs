using FluentValidation;
using Traffic.Devices.Programs;

namespace Traffic.Devices.Commands;

// A device runs only a program that is set: one with no cycle length is refused before anything is sent.
public class RunProgramCommandValidator : AbstractValidator<RunProgramCommand>
{
    public RunProgramCommandValidator(IProgramTableRepository programs)
    {
        RuleFor(x => x.ProgramNumber).InclusiveBetween(1, 16);
        RuleFor(x => x).MustAsync(async (cmd, ct) =>
            (await programs.FindAsync(cmd.DeviceId, cmd.ProgramNumber))?.CycleLength > 0)
            .WithMessage("Program has no cycle length");
    }
}
