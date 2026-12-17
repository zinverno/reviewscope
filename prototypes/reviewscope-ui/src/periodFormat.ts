export const pct = (x: number | null) =>
	x === null
		? "нет данных"
		: (100 * x).toLocaleString("ru", { maximumFractionDigits: 2 }) + "%";
const signed = (x: number) =>
	x
		.toLocaleString("ru", {
			signDisplay: "exceptZero",
			maximumFractionDigits: 2,
		})
		.replace("-", "−");
export const rate = (s: { c: number; n: number; share: number | null }) =>
	s.c + " из " + s.n + " · " + pct(s.share);

export function delta(change: { count: number; pp: number } | null) {
	return change
		? signed(change.pp) +
				" п.п. · изменение числа отметок " +
				signed(change.count)
		: "Общая динамика недоступна";
}
