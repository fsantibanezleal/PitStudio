// The rule-based agent of the `traffic` engine (spec 018 section 7.1, row `traffic`): a speed governor. Each step a vehicle that is faster than the speed
// limit is scaled down to the limit along its own velocity; it never steers, brakes for others or speeds up. No reaction time, deceleration or lane
// offset is modelled here: the behaviour constants of the B1 CPU study have no source in this spec, so the browser engine claims none (ADR-0040).
// Plain numbers in, plain numbers out: no Rapier types, so the rule is testable without the WASM.

/** The velocity the governor commands: the current one, scaled to the limit when its speed exceeds it. */
export function governedVelocity(vx: number, vy: number, speedLimitMPerS: number): [number, number] {
  const speed = Math.sqrt(vx * vx + vy * vy); // sqrt is correctly rounded in IEEE-754, hypot is not
  if (!(speed > speedLimitMPerS)) return [vx, vy];
  const k = speedLimitMPerS / speed;
  return [vx * k, vy * k];
}
