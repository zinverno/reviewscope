import { delta, pct, rate } from "./periodFormat";
import { useEffect, useRef, useState } from "react";
import type { Props } from "./Monitors";

type Page<T> = { total: number; offset: number; rows: T[] };
type Input = {
	ra: string;
	rb: string;
	a1: string;
	a2: string;
	b1: string;
	b2: string;
	zone: string;
	common: boolean;
};
type Choice = {
	run_id: string;
	snapshot_id: string;
	finished_at: string;
	status: string;
	version_id: string;
};
type Saved = { id: string; params: Input; created_at: string };
type Counts = {
	n: number;
	c: number;
	m: number;
	u: number;
	eligible: number;
	undated: number;
	outside: number;
	missing: number;
	invalid: number;
	other: number;
	local_time: number;
	anonymous: number;
	blank: number;
	small: boolean;
	share: number | null;
	among_mentions: number | null;
	missing_share: number | null;
	upper_share: number | null;
	abstention: number | null;
	defined: number | null;
};
type Side = {
	start: string;
	end: string;
	days: number;
	original: Counts;
	selected: Counts;
	excluded: number;
	problems: string[];
	declared: string[] | null;
	groups: { place: string; n: number; c: number }[];
	balance: {
		input: number;
		accepted: number;
		quarantine: number;
		duplicates: number;
		blank: number;
		eligible: number;
	};
	run_id: string;
	decision: string;
	source: string;
	snapshot: string;
	version_no: number;
	spec: { aspect_id: string; aspect_version_id: string; profile: string };
	human: { id: string; digest: string } | null;
	observed: { value?: string } | null;
	passport: {
		coverage?: string;
		covered_from?: string;
		covered_until?: string;
		received_at?: string;
	} | null;
};
type Report = {
	digest: string;
	created_at?: string;
	document: {
		a: Side;
		b: Side;
		params: Input;
		change: { count: number; pp: number } | null;
		common_places: string[] | null;
		reasons: string[];
		weights_changed: boolean;
	};
};
type Member = {
	vid: string;
	place: string;
	day: string | null;
	bucket: string;
	outcome: string;
	reason: string;
	context: string | null;
	context_start: number;
	start: number | null;
	end: number | null;
	counter: string | null;
};
const labels: Record<string, string> = {
	coverage: "Полный охват источника не заявлен.",
	basis: "Неизвестны режим или основание полноты.",
	bounds: "Границы заявленного охвата не подтверждают весь период.",
	as_of: "Неизвестное или противоречивое время наблюдения и получения.",
	places: "Нет проверенного списка точек. Уточните фильтры поставки.",
	passport: "Проверьте паспорт каждой поставки и уточните недостающие данные.",
	cumulative:
		"Для двух окон в одной поставке нужен полный накопительный снимок.",
	normalization:
		"Правила обработки различаются или неизвестны. Приведите поставки к одной схеме.",
	profile:
		"Различаются редакции аспекта, настройки или версия расчёта. Выберите запуски на одной версии.",
	filters: "Фильтры различаются. Подготовьте одинаковый отбор.",
	disjoint: "Общих точек нет. Выберите поставки с общим охватом.",
	composition: "Состав точек различается. Сравните только общие точки.",
	empty: "В одном из периодов нет пригодных датированных отзывов.",
	overlap:
		"После исправления даты один отзыв попал в оба окна. Выберите один полный накопительный снимок для двух периодов.",
};
const meaning: Record<string, string> = {
	inside: "Публикация в окне",
	outside: "Дата вне окна",
	blank: "Текст пуст",
	other: "Иная семантика времени",
	local: "Нет часового пояса",
	invalid: "Дата не разобрана",
	missing: "Нет даты",
	complaint: "Жалоба",
	mixed: "Смешанная оценка",
	positive: "Положительная",
	denial: "Отрицание жалобы",
	neutral: "Нейтральное упоминание",
	unclear: "Неясная оценка",
	topic_uncertain: "Тема неясна",
	not_mentioned: "Нет упоминания",
	excluded_blank: "Пустой текст",
	MODEL_CONTEXT: "Контекст модели",
	LOW_MARGIN: "Пограничная оценка",
	DISJOINT_STANCES: "Разные оценки в тексте",
	ALL_WINDOWS_OFF_TOPIC: "Аспект не найден",
	BLANK: "Нет текста",
};
const groups: Record<string, string> = {
	inside: "Все в окне",
	original: "Исходный срез",
	eligible: "Пригодные до отбора по датам",
	complaint: "Жалобы и смешанные",
	mention: "Упоминания",
	uncertain: "Воздержания",
	missed: "Без отметки жалобы",
	defined: "Определённые ответы",
	undated: "Без определимой даты",
	outside: "Вне окна",
	blank: "Пустые",
};
const reset = {
	periodSide: "",
	periodGroup: "",
	periodPoint: "",
	periodOffset: "",
};
const json = (value: unknown): RequestInit => ({
	method: "POST",
	headers: { "Content-Type": "application/json" },
	body: JSON.stringify(value),
});

function Summary({
	report,
	link,
	saved,
}: {
	report: Report;
	link: Props["link"];
	saved: boolean;
}) {
	const { a, b, params, change, reasons, weights_changed, common_places } =
		report.document;
	return (
		<section aria-label="Сравнение">
			<h3>
				{rate(a.selected)} → {rate(b.selected)}
			</h3>
			<strong>{delta(change)}</strong>
			{change && (
				<p>
					{a.selected.small || b.selected.small
						? "Малая выборка. "
						: "Сопоставимые окна. "}
					{(a.selected.undated > 0 || b.selected.undated > 0) &&
						"Часть дат неизвестна."}
				</p>
			)}
			<p>
				{params.common
					? "Общие точки · " + common_places?.join(", ")
					: "Исходный состав"}{" "}
				· {params.zone}. Длина окон — {a.days} и {b.days} дн.{" "}
				{a.days !== b.days &&
					"При сравнении количества учтите разную длину периодов."}
			</p>
			<p>
				Машинные отметки. В прежней авторской проверке профиль нашёл 4 из 32
				жалоб. Доля отражает работу модели. Проверьте тексты, включая отзывы без
				отметки.
			</p>
			{reasons.map((r) => (
				<p key={r}>{labels[r]}</p>
			))}
			{weights_changed && (
				<p>
					Изменились веса точек. Общая доля может двигаться в противоположную
					сторону относительно долей по точкам.
				</p>
			)}
			{a.snapshot === b.snapshot && (
				<p>Один снимок. Общие пропуски дат учитываются один раз.</p>
			)}
			{(["a", "b"] as const).map((key, i) => {
				const x = report.document[key],
					t = x.selected,
					bal = x.balance;
				const jump = (group: string, n: number, point?: number) => {
					const text =
						(point === undefined ? groups[group] : "Отзывы точки") + " · " + n;
					return saved ? (
						<a
							href={link({
								periodSide: key,
								periodGroup: group,
								periodOffset: "",
								periodPoint: point?.toString() || "",
							})}
						>
							{text}
						</a>
					) : (
						text
					);
				};
				return (
					<section key={key} aria-label={"Окно " + (i + 1)}>
						<h4>
							Период {i + 1} · с {x.start} до {x.end} исключительно · {rate(t)}
						</h4>
						{x.problems.map((r) => (
							<p key={r}>{labels[r]}</p>
						))}
						{t.small && (
							<p>
								Малая выборка. Одна отметка меняет долю больше чем на 3⅓ п.п.
							</p>
						)}
						<p>
							{jump("inside", t.n)} · {jump("complaint", t.c)} ·{" "}
							{jump("missed", t.n - t.c)}
						</p>
						<p>
							{jump("mention", t.m)}. Доля жалоб среди упоминаний — {t.c}/{t.m}{" "}
							· {pct(t.among_mentions)}
							{!t.m && " (нет упоминаний)"}.
						</p>
						<p>
							{jump("uncertain", t.u)} ({pct(t.abstention)}).{" "}
							{jump("defined", t.n - t.u)} ({pct(t.defined)}).
						</p>
						{t.n > 0 && (
							<p>
								Если считать все воздержания сначала без жалобы, затем с
								жалобой, доля составит от {pct(t.share)} до {pct(t.upper_share)}
								. Ошибки уверенных ответов здесь не учтены.
							</p>
						)}
						<p>
							{jump("eligible", t.eligible)}. {jump("undated", t.undated)} из{" "}
							{t.eligible} ({pct(t.missing_share)}). Пропусков {t.missing},
							неверных {t.invalid}, иная семантика {t.other}, время без зоны{" "}
							{t.local_time}. {jump("outside", t.outside)}.{" "}
							{jump("blank", t.blank)}.
						</p>
						{params.common && (
							<p>
								{jump("original", x.original.n)} · {rate(x.original)}. Исключено
								из окна {x.excluded}.
							</p>
						)}
						<p>Точки и их вес в окне</p>
						<ul>
							{[
								...new Set([
									...(x.declared || []),
									...x.groups.map((g) => g.place),
								]),
							].map((place) => {
								const index = x.groups.findIndex((g) => g.place === place),
									g = x.groups[index],
									used = !params.common || common_places?.includes(place);
								return (
									<li key={place}>
										{place} ·{" "}
										{g ? (
											<>
												{g.c}/{g.n} ({pct(g.n ? g.c / g.n : null)}) ·{" "}
												{jump(used ? "inside" : "original", g.n, index)}
											</>
										) : (
											"нет отзывов"
										)}{" "}
										· {used ? pct(t.n ? (g?.n || 0) / t.n : null) : "исключена"}
									</li>
								);
							})}
						</ul>
						<p>
							Анонимных в окне {t.anonymous}. Между поставками их нельзя надёжно
							сопоставить. Отсутствие записи не подтверждает удаление.
						</p>
						<p>
							Наблюдение {x.observed?.value || "неизвестно"}. Получено{" "}
							{x.passport?.received_at || "неизвестно"}. Заявленный охват{" "}
							{x.passport?.coverage || "неизвестен"} ·{" "}
							{x.passport?.covered_from || "?"} —{" "}
							{x.passport?.covered_until || "?"}.
						</p>
						{(i === 0 || a.snapshot !== b.snapshot) && (
							<p>
								Вся поставка · вход {bal.input}, принято {bal.accepted},
								карантин {bal.quarantine}, подтверждённые дубли {bal.duplicates}
								. Пустых {bal.blank}, пригодных {bal.eligible}.
							</p>
						)}
						<p>
							Снимок {x.snapshot} · монитор v{x.version_no} ·{" "}
							<a
								href={link({
									compare: "",
									...reset,
									monitorVersion: "",
									monitorRun: x.run_id,
								})}
							>
								Запуск {x.run_id}
							</a>
						</p>
						{x.human && (
							<a
								href={link({
									view: "decisions",
									source: x.source,
									candidateSource: x.source,
									snapshot: x.snapshot,
									aspect: x.spec.aspect_id,
									aspectVersion: x.spec.aspect_version_id,
									decisionRun: x.decision,
									human: "result",
									reviewResult: x.human.id,
								})}
							>
								Отдельная ручная редакция {x.human.id}
							</a>
						)}
						<details>
							<summary>Паспорт, версии и квитанция</summary>
							<pre style={{ whiteSpace: "pre-wrap" }}>
								{JSON.stringify(x, null, 2)}
							</pre>
						</details>
					</section>
				);
			})}
			<details>
				<summary>Контрольная сумма сравнения</summary>
				{report.digest} {report.created_at}
			</details>
		</section>
	);
}

function Evidence({
	rows,
	side,
	group,
	link,
}: {
	rows: Page<Member>;
	side: Side;
	group: string;
	link: Props["link"];
}) {
	return (
		<>
			<a href={link(reset)}>Вернуться к сравнению</a>
			<h3>
				{groups[group]} · {rows.total}
			</h3>
			<p>
				Источник {side.source} · снимок {side.snapshot} · профиль{" "}
				{side.spec.profile}
			</p>
			{rows.rows.map((x) => {
				const chars = Array.from(x.context || "");
				const start = (x.start ?? 0) - x.context_start,
					end = (x.end ?? 0) - x.context_start;
				return (
					<article key={x.vid}>
						<h4>
							{x.place} · {x.day || "Нет даты"} · {meaning[x.outcome]}
						</h4>
						<p>
							Версия {x.vid} · {meaning[x.bucket]} · {meaning[x.reason]}
						</p>
						<blockquote>
							{chars.slice(0, start).join("")}
							<mark>{chars.slice(start, end).join("")}</mark>
							{chars.slice(end).join("") || (!x.context ? "Пустой текст" : "")}
						</blockquote>
						{x.counter && <p>Другой фрагмент · {x.counter}</p>}
					</article>
				);
			})}
			{rows.offset > 0 && (
				<a href={link({ periodOffset: String(rows.offset - 8) })}>
					Предыдущие отзывы
				</a>
			)}{" "}
			{rows.offset + 8 < rows.total && (
				<a href={link({ periodOffset: String(rows.offset + 8) })}>
					Следующие отзывы
				</a>
			)}
		</>
	);
}
type Screen = {
	report?: Report;
	members?: Page<Member>;
	history?: Page<Saved>;
	choices?: Page<Choice>;
};
export function PeriodComparisons({
	workspace,
	project,
	source,
	search,
	api,
	link,
}: Props) {
	const q = new URLSearchParams(search),
		monitor = q.get("monitor"),
		id = q.get("compare"),
		saved = id !== "new";
	const root =
			"/workspaces/" +
			workspace +
			"/projects/" +
			project +
			"/monitors/" +
			monitor,
		base = root + "/periods/comparisons";
	const side = q.get("periodSide"),
		group = q.get("periodGroup") || "inside",
		point = q.get("periodPoint"),
		offset = q.get("periodOffset") || "0";
	const [data, setData] = useState<Screen>(),
		[error, setError] = useState(""),
		[busy, setBusy] = useState(false);
	const [page, setPage] = useState(0),
		[history, setHistory] = useState(0);
	const [form, setForm] = useState<Input>({
		ra: "",
		rb: "",
		a1: "",
		a2: "",
		b1: "",
		b2: "",
		zone: "Europe/Moscow",
		common: false,
	});
	const publishing = useRef(false);
	const [preview, setPreview] = useState<Input>();
	const pending = useRef<AbortController | null>(null),
		key = useRef("");
	const address = (value: string) => link({ ...reset, compare: value });
	useEffect(() => {
		let timer: ReturnType<typeof setTimeout>;
		const query = "?source_id=" + encodeURIComponent(source);
		const clear = () => {
			clearTimeout(timer);
			pending.current?.abort();
		};
		async function read(force: boolean) {
			if (!force && publishing.current) return;
			publishing.current = false;
			clear();
			if (force || document.hidden) setData(undefined);
			setBusy(false);
			if (document.hidden) return;
			const ctl = new AbortController();
			pending.current = ctl;
			const opts = { signal: ctl.signal };
			try {
				const next: Screen = {};
				if (saved) {
					const url = base + "/" + encodeURIComponent(id || "");
					next.report = await api<Report>(url + query, opts);
					if (side) {
						const args = new URLSearchParams({
							side,
							group,
							offset,
							...(point ? { point } : {}),
						});
						next.members = await api(
							url + "/members" + query + "&" + args,
							opts,
						);
					}
				} else {
					[next.choices, next.history] = await Promise.all([
						api<Page<Choice>>(
							root + "/history" + query + "&offset=" + page,
							opts,
						),
						api<Page<Saved>>(base + query + "&offset=" + history, opts),
					]);
					if (preview)
						next.report = await api<Report>(base + "/preview", {
							...opts,
							...json({ ...preview, source_id: source }),
						});
				}
				if (!ctl.signal.aborted) {
					setData(next);
					if (saved || preview) setError("");
				}
			} catch (e) {
				if (!ctl.signal.aborted) {
					setData(undefined);
					setError((e as Error).message);
					if (preview) setPreview(undefined);
				}
			} finally {
				if (!ctl.signal.aborted)
					timer = setTimeout(() => void read(false), 10000);
			}
		}
		const focus = () => void read(true);
		window.addEventListener("focus", focus);
		window.addEventListener("pageshow", focus);
		document.addEventListener("visibilitychange", focus);
		focus();
		return () => {
			clear();
			window.removeEventListener("focus", focus);
			window.removeEventListener("pageshow", focus);
			document.removeEventListener("visibilitychange", focus);
		};
	}, [
		api,
		source,
		root,
		base,
		id,
		saved,
		side,
		group,
		offset,
		point,
		preview,
		page,
		history,
	]);
	const report = data?.report;
	function edit(changes: Partial<Input>) {
		setForm({ ...form, ...changes, common: false });
		setError("");
		setPreview(undefined);
	}
	function prepare(common: boolean) {
		setError("");
		key.current = crypto.randomUUID();
		setPreview({ ...form, common });
	}
	async function publish() {
		if (!report || !preview || busy) return;
		setBusy(true);
		publishing.current = true;
		const ctl = pending.current;
		try {
			const reply = await api<{ id: string }>(base, {
				signal: ctl?.signal,
				...json({
					...preview,
					source_id: source,
					digest: report.digest,
					idempotency_key: key.current,
				}),
			});
			if (!ctl?.signal.aborted) window.location.assign(address(reply.id));
		} catch (e) {
			if (!ctl?.signal.aborted) {
				publishing.current = false;
				setPreview(undefined);
				setBusy(false);
				setError((e as Error).message);
			}
		}
	}
	const invalid = form.a1 >= form.a2 || form.a2 > form.b1 || form.b1 >= form.b2;
	const complete = Object.values({ ...form, common: true }).every(Boolean);
	return (
		<section style={{ overflowWrap: "anywhere" }}>
			<a href={link({ compare: "", ...reset })}>К монитору</a>
			<h2>Сравнить периоды</h2>
			{error && <p role="alert">{error}</p>}
			{!data && !error && <p role="status">Проверяем доступ…</p>}
			{saved && (
				<p>
					<a href={address("new")}>Другой выбор и история</a>
				</p>
			)}
			{data?.members && report && side && (side === "a" || side === "b") ? (
				<Evidence
					rows={data.members}
					group={group}
					side={report.document[side]}
					link={link}
				/>
			) : (
				<>
					{data?.choices && (
						<>
							<p>
								Выберите завершённые запуски одного источника. Можно дважды
								выбрать один полный накопительный снимок. Первая дата входит в
								период, последняя — первый день после него. Учитывается
								публикация отзыва.
							</p>
							{(["a", "b"] as const).map((k, i) => {
								const run = k === "a" ? "ra" : "rb",
									lo = k === "a" ? "a1" : "b1",
									hi = k === "a" ? "a2" : "b2";
								const options =
									data.choices?.rows.filter((x) => x.status === "succeeded") ||
									[];
								return (
									<fieldset key={k} style={{ minWidth: 0 }}>
										<legend>Период {i + 1}</legend>
										<label>
											Запуск {i + 1}{" "}
											<select
												style={{ maxWidth: "100%" }}
												value={form[run]}
												onChange={(e) => edit({ [run]: e.target.value })}
											>
												<option value="">Выберите результат</option>
												{form[run] &&
													!options.some((x) => x.run_id === form[run]) && (
														<option value={form[run]}>
															Выбор с другой страницы
														</option>
													)}
												{options.map((x) => (
													<option key={x.run_id} value={x.run_id}>
														{x.finished_at} · снимок {x.snapshot_id} · редакция{" "}
														{x.version_id} · {x.run_id}
													</option>
												))}
											</select>
										</label>
										<p>
											<label>
												Начало {i + 1}{" "}
												<input
													type="date"
													value={form[lo]}
													onChange={(e) => edit({ [lo]: e.target.value })}
												/>
											</label>{" "}
											<label>
												Конец {i + 1}{" "}
												<input
													type="date"
													value={form[hi]}
													onChange={(e) => edit({ [hi]: e.target.value })}
												/>
											</label>
										</p>
									</fieldset>
								);
							})}
							{page > 0 && (
								<button type="button" onClick={() => setPage(page - 25)}>
									Предыдущие запуски
								</button>
							)}
							{page + 25 < data.choices.total && (
								<button type="button" onClick={() => setPage(page + 25)}>
									Следующие запуски
								</button>
							)}
							<p>
								<label>
									Часовой пояс{" "}
									<select
										value={form.zone}
										onChange={(e) => edit({ zone: e.target.value })}
									>
										<option>Europe/Moscow</option>
										<option>UTC</option>
									</select>
								</label>
							</p>
							{complete && invalid && (
								<p role="alert">
									Выберите два непустых периода по порядку, без пересечения.
								</p>
							)}
							<button
								type="button"
								disabled={!complete || invalid || busy}
								onClick={() => prepare(false)}
							>
								Проверить сравнение
							</button>
						</>
					)}
					{report && (saved || preview) && (
						<>
							<Summary report={report} link={link} saved={saved} />
							{!saved && (
								<>
									{report.document.common_places &&
										report.document.reasons.includes("composition") && (
											<button
												type="button"
												disabled={busy}
												onClick={() => prepare(true)}
											>
												Пересчитать по общим точкам
											</button>
										)}
									<button type="button" disabled={busy} onClick={publish}>
										Сохранить сравнение и открыть отзывы
									</button>
								</>
							)}
						</>
					)}
					{data?.history && (
						<>
							<h3>История сравнений</h3>
							{!data.history.total && <p>Нет доступных сравнений.</p>}
							<ul>
								{data.history.rows.map(({ id, created_at, params: x }) => (
									<li key={id}>
										<a href={address(id)}>
											{x.a1} — {x.a2} и {x.b1} — {x.b2} · {x.zone} ·{" "}
											{created_at}
										</a>
									</li>
								))}
							</ul>
							{history > 0 && (
								<button type="button" onClick={() => setHistory(history - 25)}>
									Назад по истории
								</button>
							)}
							{history + 25 < data.history.total && (
								<button type="button" onClick={() => setHistory(history + 25)}>
									Дальше по истории
								</button>
							)}
						</>
					)}
				</>
			)}
		</section>
	);
}
