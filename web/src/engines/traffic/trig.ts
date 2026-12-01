// Sine and cosine from IEEE-754 addition, multiplication and division only, which every JavaScript engine rounds the same way. `Math.sin` and `Math.cos`
// may differ in the last bit between engines, and the traffic parity (FR-018-54) needs the initial velocity of a vehicle to be the same binary64 value in
// Chromium, Firefox, WebKit and Node (spec 018 section 7.2: initial states are never computed with Math.sin or Math.cos in the browser).
//
// Range reduction by the nearest multiple of pi/2 with the two-part constant of Cody and Waite, then the Taylor series on |r| <= pi/4, whose first
// omitted term (r^27 / 27!) is below 1e-24, in Horner form.

const PIO2_HI = 1.5707963267341256; // the leading 33 bits of pi/2
const PIO2_LO = 6.077100506506192e-11; // pi/2 minus PIO2_HI
const INV_PIO2 = 0.6366197723675814; // 2 / pi

function sinCosReduced(r: number): [number, number] {
  const r2 = r * r;
  // sin r = r (1 - r2/(2 3) (1 - r2/(4 5) (1 - ...))) and cos r = 1 - r2/2 (1 - r2/(3 4) (1 - ...)), 13 and 12 terms
  let s = 1;
  for (let k = 13; k >= 1; k--) s = 1 - (r2 / (2 * k * (2 * k + 1))) * s;
  let c = 1;
  for (let k = 12; k >= 1; k--) c = 1 - (r2 / ((2 * k - 1) * (2 * k))) * c;
  return [r * s, c];
}

/** [sin x, cos x] for |x| <= 1e5. */
export function sinCos(x: number): [number, number] {
  const k = Math.round(x * INV_PIO2);
  const r = x - k * PIO2_HI - k * PIO2_LO;
  const [s, c] = sinCosReduced(r);
  switch (((k % 4) + 4) % 4) {
    case 0:
      return [s, c];
    case 1:
      return [c, -s];
    case 2:
      return [-s, -c];
    default:
      return [-c, s];
  }
}
