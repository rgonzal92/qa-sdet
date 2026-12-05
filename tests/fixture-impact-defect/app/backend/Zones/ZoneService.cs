namespace TrafficUi.Zones;

public class ZoneService
{
    private readonly List<Zone> _zones = new();
    public IEnumerable<Zone> All() => _zones;
    public Zone Save(ZoneInput input) { var z = new Zone(input.Id ?? _zones.Count + 1, input.Name, input.Speed); _zones.Add(z); return z; }
}
