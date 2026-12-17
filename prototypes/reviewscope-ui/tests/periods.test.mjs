import assert from "node:assert/strict";
import test from "node:test";
import { delta, rate } from "../src/periodFormat.ts";

test("machine counts and percentage points keep independent directions", () => {
	assert.equal(rate({ c: 120, n: 1000, share: 0.12 }), "120 из 1000 · 12%");
	assert.equal(rate({ c: 180, n: 2000, share: 0.09 }), "180 из 2000 · 9%");
	assert.equal(
		delta({ pp: -3, count: 60 }),
		"−3 п.п. · изменение числа отметок +60",
	);
	assert.equal(
		delta({ pp: 0, count: 120 }),
		"0 п.п. · изменение числа отметок +120",
	);
	assert.equal(
		delta({ pp: 100 / 6, count: 1 }),
		"+16,67 п.п. · изменение числа отметок +1",
	);
});
test("no data, no marks and suppressed comparison stay distinct", () => {
	assert.equal(rate({ c: 0, n: 0, share: null }), "0 из 0 · нет данных");
	assert.equal(rate({ c: 0, n: 100, share: 0 }), "0 из 100 · 0%");
	assert.equal(delta(null), "Общая динамика недоступна");
});
