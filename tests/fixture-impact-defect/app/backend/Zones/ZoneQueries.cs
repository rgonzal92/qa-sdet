using HotChocolate;
using HotChocolate.Types;

namespace TrafficUi.Zones;

[ExtendObjectType("Query")]
public class ZoneQueries
{
    public IEnumerable<Zone> GetZones([Service] ZoneService zones) => zones.All();
}
