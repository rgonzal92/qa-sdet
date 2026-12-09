using FluentValidation;

namespace Traffic.Devices.Programs;

public record ProgramRowBody(int CycleLength);

// A program's cycle length in seconds. 0 clears the program: it is not set.
public class ProgramRowValidator : AbstractValidator<ProgramRowBody>
{
    public ProgramRowValidator()
    {
        RuleFor(x => x.CycleLength).InclusiveBetween(0, 255).WithMessage("Cycle length must be 0 to 255 seconds");
    }
}
