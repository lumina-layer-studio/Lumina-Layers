/**
 * CAM16-UCS (D65, CIE 1964 10°) for the small palette choices made in the UI.
 * Constants, viewing conditions, and operation order mirror core/color_science.
 */

export type RgbTriple = readonly [number, number, number];
export type Cam16UcsTriple = readonly [number, number, number];

function mapTriple(
  values: RgbTriple,
  project: (value: number, index: number) => number,
): RgbTriple {
  return [project(values[0], 0), project(values[1], 1), project(values[2], 2)];
}

const RGB_TO_XYZ_D65_2DEG: readonly RgbTriple[] = [
  [0.4124564, 0.3575761, 0.1804375],
  [0.2126729, 0.7151522, 0.072175],
  [0.0193339, 0.119192, 0.9503041],
];
const WHITE_D65_2DEG: RgbTriple = [0.95047, 1.0, 1.08883];
const WHITE_D65_10: RgbTriple = [0.94811, 1.0, 1.07304];
const WHITE_SCALE = mapTriple(
  WHITE_D65_10,
  (value, index) => value / WHITE_D65_2DEG[index],
);
const RGB_TO_XYZ_D65: readonly RgbTriple[] = RGB_TO_XYZ_D65_2DEG.map(
  (row, index) => mapTriple(row, (value) => value * WHITE_SCALE[index]),
);

function decodeSrgbChannel(value: number): number {
  return value <= 0.04045
    ? value / 12.92
    : ((Math.max(value, 0.0) + 0.055) / 1.055) ** 2.4;
}

// The backend uses this same 256-entry transfer table for byte sRGB.
const SRGB_U8_TO_LINEAR = Array.from({ length: 256 }, (_, value) =>
  decodeSrgbChannel(value / 255.0),
);

const XW = WHITE_D65_10[0] * 100.0;
const YW = WHITE_D65_10[1] * 100.0;
const ZW = WHITE_D65_10[2] * 100.0;
const GRAY_Y = RGB_TO_XYZ_D65[1].reduce((sum, value) => sum + value, 0.0);

// CIE reference viewing conditions: 1000 lx, 20% gray background, avg surround.
const YB = 20.0;
const LA = (1000.0 / Math.PI) * 0.2;
const C_SURR = 0.69;
const NC = 1.0;

const M16: readonly RgbTriple[] = [
  [0.401288, 0.650173, -0.051461],
  [-0.250268, 1.204414, 0.045854],
  [-0.002079, 0.048952, 0.953127],
];

function dot(row: RgbTriple, values: RgbTriple): number {
  return row[0] * values[0] + row[1] * values[1] + row[2] * values[2];
}

const WHITE_CONE: RgbTriple = [
  dot(M16[0], [XW, YW, ZW]),
  dot(M16[1], [XW, YW, ZW]),
  dot(M16[2], [XW, YW, ZW]),
];
const ADAPTATION = mapTriple(WHITE_CONE, (value) => 100.0 / value);

const K_A = 1.0 / (5.0 * LA + 1.0);
const K_A4 = K_A ** 4;
const FL =
  0.2 * K_A4 * (5.0 * LA) +
  0.1 * (1.0 - K_A4) ** 2 * (5.0 * LA) ** (1.0 / 3.0);
const FL_100 = FL / 100.0;
const FL_025 = FL ** 0.25;

const N_BG = YB / YW;
const Z_BG = 1.48 + Math.sqrt(N_BG);
const NBB = 0.725 * Math.pow(N_BG, -0.2);
const NCB = NBB;
const POW_A = C_SURR * Z_BG;
const ALPHA_SCALE = (1.64 - 0.29 ** N_BG) ** 0.73;
const T_COEFF = (50000.0 / 13.0) * NC * NCB;

const RAW_W_X = FL ** 0.42;
const RAW_W = (400.0 * RAW_W_X) / (RAW_W_X + 27.13) + 0.1;
const AW = (2.0 * RAW_W + RAW_W + 0.05 * RAW_W - 0.305) * NBB;

function nonlinearResponse(value: number): number {
  const powered = (FL_100 * Math.abs(value)) ** 0.42;
  const scaled = (400.0 * powered) / (powered + 27.13);
  return (value >= 0.0 ? scaled : -scaled) + 0.1;
}

function linearSrgbToXyz100(rgb: RgbTriple): [number, number, number] {
  const linear: RgbTriple = [
    SRGB_U8_TO_LINEAR[rgb[0]],
    SRGB_U8_TO_LINEAR[rgb[1]],
    SRGB_U8_TO_LINEAR[rgb[2]],
  ];
  const xyz: [number, number, number] = [
    dot(RGB_TO_XYZ_D65[0], linear) * 100.0,
    dot(RGB_TO_XYZ_D65[1], linear) * 100.0,
    dot(RGB_TO_XYZ_D65[2], linear) * 100.0,
  ];
  // Preserve the exact neutral axis despite the legacy matrix Y-row sum.
  if (
    Math.abs(xyz[0] * (ZW / XW) - xyz[2]) < 1e-12 &&
    Math.abs(xyz[0] * (YW / XW) * GRAY_Y - xyz[1]) < 1e-12
  ) {
    xyz[1] = xyz[0] * (YW / XW);
  }
  return xyz;
}

/** Convert byte sRGB to CAM16-UCS (J′, a′, b′), matching the backend. */
export function srgbToCam16Ucs(rgb: RgbTriple): [number, number, number] {
  const xyz = linearSrgbToXyz100(rgb);
  const r = dot(M16[0], xyz) * ADAPTATION[0];
  const g = dot(M16[1], xyz) * ADAPTATION[1];
  const b = dot(M16[2], xyz) * ADAPTATION[2];

  const ra = nonlinearResponse(r);
  const ga = nonlinearResponse(g);
  const ba = nonlinearResponse(b);
  const ca = ra - (12.0 / 11.0) * ga + (1.0 / 11.0) * ba;
  const cb = (ra + ga - 2.0 * ba) / 9.0;
  const cab = Math.sqrt(ca * ca + cb * cb);

  const achromatic = (2.0 * ra + ga + 0.05 * ba - 0.305) * NBB;
  const lightnessJ =
    achromatic <= 0.0 ? 0.0 : 100.0 * (achromatic / AW) ** POW_A;
  const jPrime = (1.7 * lightnessJ) / (1.0 + 0.007 * lightnessJ);
  const u = ra + ga + (21.0 / 20.0) * ba;
  if (cab <= 1e-12 || u <= 1e-12 || lightnessJ <= 0.0) {
    return [Math.abs(jPrime - 100.0) < 1e-12 ? 100.0 : jPrime, 0.0, 0.0];
  }

  let hue = Math.atan2(cb, ca);
  if (hue < 0.0) hue += 2.0 * Math.PI;
  const eccentricity = 0.25 * (Math.cos(hue + 2.0) + 3.8);
  const tValue = (T_COEFF * eccentricity * cab) / u;
  const alpha = tValue ** 0.9 * ALPHA_SCALE;
  const chroma = alpha * Math.sqrt(lightnessJ / 100.0);
  const colorfulness = chroma * FL_025;
  const mPrime = Math.log1p(0.0228 * colorfulness) / 0.0228;
  return [jPrime, mPrime * Math.cos(hue), mPrime * Math.sin(hue)];
}

/** Euclidean perceptual distance between two CAM16-UCS coordinates. */
export function cam16UcsDistance(
  first: Cam16UcsTriple,
  second: Cam16UcsTriple,
): number {
  const dj = first[0] - second[0];
  const da = first[1] - second[1];
  const db = first[2] - second[2];
  return Math.sqrt(dj * dj + da * da + db * db);
}
