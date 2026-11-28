// Assertions for the browser tests.

const show = (x) => JSON.stringify(x);

export function eq(actual, expected, what = "value") {
  if (!Object.is(actual, expected) && show(actual) !== show(expected)) {
    throw new Error(`${what}: got ${show(actual)}, want ${show(expected)}`);
  }
}

export function ok(value, what = "condition") {
  if (!value) throw new Error(`${what} is not true`);
}

export function near(actual, expected, tolerance, what = "value") {
  if (!(Math.abs(actual - expected) <= tolerance)) {
    throw new Error(`${what}: got ${actual}, want ${expected} +- ${tolerance}`);
  }
}
