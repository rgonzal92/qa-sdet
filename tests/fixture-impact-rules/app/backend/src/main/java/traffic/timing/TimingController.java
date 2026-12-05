package traffic.timing;

import org.springframework.security.access.prepost.PreAuthorize;
import org.springframework.web.bind.annotation.*;

@RestController
public class TimingController {
    private final TimingRules rules;

    public TimingController(TimingRules rules) { this.rules = rules; }

    @PutMapping("/api/timing")
    @PreAuthorize("hasAnyRole('OPERATOR','SUPERVISOR') and @flags.has('ADAPTIVE_TIMING')")
    public Timing save(@RequestBody TimingRequest body, Principal user) {
        rules.check(body, user);
        return body.toTiming();
    }
}
