using Traffic.Devices.Programs;

namespace Traffic.Devices.Schedule;

public record ScheduleEntry(string Time, int ProgramNumber, int CycleLength);

// The daily schedule: each entry with the cycle length of the program it switches to.
public class ScheduleService
{
    private readonly IProgramTableRepository _programs;
    private readonly IScheduleStore _store;

    public ScheduleService(IProgramTableRepository programs, IScheduleStore store) { _programs = programs; _store = store; }

    public async Task<IReadOnlyList<ScheduleEntry>> ForDeviceAsync(Guid deviceId)
    {
        var entries = new List<ScheduleEntry>();
        foreach (var e in await _store.EntriesAsync(deviceId))
        {
            var program = await _programs.FindAsync(deviceId, e.ProgramNumber);
            entries.Add(new ScheduleEntry(e.Time, e.ProgramNumber, program?.CycleLength ?? 0));
        }
        return entries;
    }
}

public interface IScheduleStore
{
    Task<IReadOnlyList<(string Time, int ProgramNumber)>> EntriesAsync(Guid deviceId);
}
