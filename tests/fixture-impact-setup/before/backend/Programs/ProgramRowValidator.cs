using FluentValidation;

namespace Traffic.Devices.Programs;

public record ProgramRowBody(int CycleLength);

// A program's cycle length in seconds.
public class ProgramRowValidator : AbstractValidator<ProgramRowBody>
{
    public ProgramRowValidator()
    {
        RuleFor(x => x.CycleLength).InclusiveBetween(1, 255).WithMessage("Cycle length must be 1 to 255 seconds");
    }
}
