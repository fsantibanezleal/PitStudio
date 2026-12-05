// Generalised Hoek-Brown strength and its instantaneous Mohr-Coulomb pair (spec 010 FR-010-02). Port of pitstudio.slope.hoekbrown
// (Hoek, Carranza-Torres and Corkum 2002; Hoek and Brown 2018; Balmer 1952 parametric form of the envelope), scalar form: the
// bracketed Newton iteration of the reference runs on one value. Stresses in MPa except where a name says kPa.
const E_A = Math.exp(-20 / 3);

export interface HoekBrownParameters {
  mb: number;
  s: number;
  a: number;
}

/** (m_b, s, a) of the generalised criterion. */
export function hoekBrownParameters(gsi: number, mI: number, d: number): HoekBrownParameters {
  return {
    mb: mI * Math.exp((gsi - 100) / (28 - 14 * d)),
    s: Math.exp((gsi - 100) / (9 - 3 * d)),
    a: 0.5 + (Math.exp(-gsi / 15) - E_A) / 6,
  };
}

interface Balmer {
  s1: number;
  k: number;
  sn: number;
  dsn: number;
}

function balmer(s3: number, p: HoekBrownParameters, sci: number): Balmer {
  const t = (p.mb * s3) / sci + p.s;
  const s1 = s3 + sci * t ** p.a;
  const k = 1 + p.a * p.mb * t ** (p.a - 1);
  const dk = p.a * (p.a - 1) * p.mb * (p.mb / sci) * t ** (p.a - 2);
  const sn = (s1 + k * s3) / (k + 1);
  const dsn = (2 * k * (k + 1) + dk * (s3 - s1)) / (k + 1) ** 2;
  return { s1, k, sn, dsn };
}

/** Instantaneous (c' kPa, phi' deg) of the envelope at the effective normal stress `snKpa` (kPa). */
export function hoekBrownToMohrCoulomb(
  gsi: number,
  mI: number,
  sigmaCiMpa: number,
  d: number,
  snKpa: number,
): { cKpa: number; phiDeg: number } {
  const p = hoekBrownParameters(gsi, mI, d);
  const target = Math.max(snKpa, 0) / 1000;
  const atZero = balmer(0, p, sigmaCiMpa).sn >= target;
  let x = 0;
  if (!atZero) {
    let lo = 0;
    let hi = target;
    x = 0.5 * target;
    for (let it = 0; it < 100; it++) {
      const b = balmer(x, p, sigmaCiMpa);
      const f = b.sn - target;
      if (f < 0) lo = x;
      if (f > 0) hi = x;
      const step = x - f / b.dsn;
      const bad = !Number.isFinite(step) || step <= lo || step >= hi;
      const next = bad ? 0.5 * (lo + hi) : step;
      const done = Math.abs(next - x) <= 1e-15 * Math.max(target, 1e-300) + 1e-300;
      x = next;
      if (done) break;
    }
  }
  const { s1, k } = balmer(x, p, sigmaCiMpa);
  const phiDeg = (Math.asin((k - 1) / (k + 1)) * 180) / Math.PI;
  const cKpa = Math.max(((s1 - k * x) / (2 * Math.sqrt(k))) * 1000, 0);
  return { cKpa, phiDeg };
}
