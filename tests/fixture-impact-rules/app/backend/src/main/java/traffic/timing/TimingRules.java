package traffic.timing;

import org.springframework.stereotype.Service;

@Service
public class TimingRules {
    public void check(TimingRequest body, Principal user) {
        if (body.maxGreen() == null) return;
        int max = user.hasRole("SUPERVISOR") ? 180 : 120;
        if (body.maxGreen() < 10 || body.maxGreen() > max)
            throw new IllegalArgumentException("Max green must be 10-" + max + " seconds");
    }
}
