using HotChocolate;
using HotChocolate.Types;

namespace TrafficUi.Zones;

[ExtendObjectType("Mutation")]
public class ZoneMutations
{
    public Zone SaveZone(ZoneInput input, [Service] ZoneService zones)
    {
        if (input.Speed < 0 || input.Speed > 120)
            throw new GraphQLException("Speed must be 0-120");
        return zones.Save(input);
    }
}
