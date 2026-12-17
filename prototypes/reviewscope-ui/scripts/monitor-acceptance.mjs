import { setFixtureMode } from "./poll-acceptance.mjs";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { join } from "node:path";

export async function checkMonitors(
	page,
	origin,
	fixture,
	engine,
	media,
	stage,
) {
	const scope = new URLSearchParams({
		workspace: fixture.w,
		source: fixture.s,
		project: fixture.monitorProject,
	});
	const home = origin + "/cabinet/?" + scope;
	const aspects =
		"/api/v1/workspaces/" +
		fixture.w +
		"/projects/" +
		fixture.monitorProject +
		"/aspects";
	const saveAspect = (payload) =>
		page.evaluate(
			async ({ aspects, payload }) => {
				const reply = await fetch(aspects, {
					method: "POST",
					headers: { "Content-Type": "application/json", "X-RS-CSRF": "1" },
					body: JSON.stringify({
						payload,
						idempotency_key: crypto.randomUUID(),
					}),
				});
				if (reply.status !== 201) throw Error("aspect create " + reply.status);
				return reply.json();
			},
			{ aspects, payload },
		);
	const definition = await saveAspect(fixture.monitorDefinition);
	const upload = async (name) => {
		stage("upload " + name);
		await page.goto(home);
		await page.getByLabel("p1", { exact: true }).check();
		await page.getByLabel("p2", { exact: true }).check();
		await page
			.getByLabel("Файл", { exact: true })
			.setInputFiles(join(fixture.csv, name + ".csv"));
		if (!(await page.getByLabel("Mapping (JSON)", { exact: true }).isVisible()))
			await page.getByText("Сопоставление и паспорт", { exact: true }).click();
		await page
			.getByLabel("Mapping (JSON)", { exact: true })
			.fill(await readFile(join(fixture.csv, "mapping.json"), "utf8"));
		await page
			.getByLabel("Паспорт (JSON)", { exact: true })
			.fill(await readFile(join(fixture.csv, name + ".passport.json"), "utf8"));
		await page
			.getByRole("button", { name: "Предпросмотр", exact: true })
			.click();
		await page
			.getByRole("button", { name: "Подтвердить и создать снимок" })
			.click();
		const open = page.getByRole("link", { name: "Открыть снимок" });
		await open.waitFor();
		return new URL(await open.getAttribute("href"), origin).searchParams.get(
			"snapshot",
		);
	};
	stage("save monitor");
	const title = (fixture.pilotPair ? "Выдача · " : "Очередь · ") + engine;
	await page.getByRole("link", { name: "Сохранённые мониторы" }).press("Enter");
	await page.getByLabel("Название", { exact: true }).fill(title);
	await page
		.getByLabel("Сохранённый аспект")
		.selectOption(definition.aspect_id + "/" + definition.version_id);
	await page
		.getByRole("button", { name: "Сохранить монитор", exact: true })
		.press("Enter");
	await page.getByRole("heading", { name: `${title} · v1` }).waitFor();
	const monitor = page.url();
	const enqueue = async (snap) => {
		await page.goto(monitor);
		stage("select admitted delivery");
		const select = page.getByLabel("Поставка", { exact: true });
		await select.waitFor();
		await select.selectOption(snap);
		stage("enqueue");
		await page
			.getByRole("button", { name: "Проверить поставку" })
			.press("Enter");
		await page.waitForURL((url) => url.searchParams.has("monitorRun"));
	};
	const run = async (snap) => {
		await enqueue(snap);
		stage("open succeeded run");
		await page
			.getByRole("link", { name: "Решения и доказательства PR-22" })
			.waitFor({ timeout: 20000 });
		return page.url();
	};
	if (fixture.pilotPair) {
		const first = await run(fixture.pilotPair[0]);
		const second = await run(fixture.pilotPair[1]);
		await page
			.getByText(/Пригодных переиспользовано 2, рассчитано 4/)
			.waitFor();
		const save = () =>
			compare(first, ["2026-09-01", "2026-10-01", "2026-11-01"], true, second);
		const original = await save();
		await checkHandover(page, original, stage);
		const pinned = await save();
		await page
			.getByRole("link", { name: /Отдельная ручная редакция/ })
			.nth(1)
			.waitFor();
		if (media)
			await page.screenshot({
				path: join(media, `handover-${engine}.png`),
				fullPage: true,
			});
		await page.goto(original);
		await page.getByRole("heading", { name: /0 из 3 .*0 из 3/ }).waitFor();
		assert.equal(
			await page
				.getByRole("link", { name: /Отдельная ручная редакция/ })
				.count(),
			0,
		);
		const comparisons = [original, pinned].map((url) =>
			new URL(url).searchParams.get("compare"),
		);
		console.log(JSON.stringify({ engine, comparisons }));
		if (fixture.walkthrough && engine === "chromium") {
			await page.goto(monitor);
			await page.getByRole("heading", { name: `${title} · v1` }).waitFor();
			await setFixtureMode(fixture.pollControl, "walkthrough");
			await page.waitForEvent("close", { timeout: 0 });
			await setFixtureMode(fixture.pollControl, "ready");
		}
		return;
	}
	const a = await upload("a");
	stage("cancel queued request");
	const mode = (value) => setFixtureMode(fixture.pollControl, value);
	await mode("pause");
	await enqueue(a);
	await page.getByRole("button", { name: "Отменить запуск" }).press("Enter");
	await page.getByRole("link", { name: /^Отменён ·/ }).waitFor();
	await mode("ready");
	stage("first result");
	const runA = await run(a);
	const b = await upload("b");
	stage("revoked attempt");
	await mode("pause");
	await enqueue(b);
	await mode("monitor_denied");
	await mode("ready");
	await page.reload();
	await page.getByText(/Ошибка · verify ·.*ACCESS_REVOKED/).waitFor();
	stage("incremental result");
	const runB = await run(b);
	await page.getByText(/Пригодных переиспользовано 2, рассчитано 4/).waitFor();
	await page.getByText(/Новой поставки нет/).waitFor();
	for (const width of [320, 390, 1366, 1920]) {
		await page.setViewportSize({ width, height: 800 });
		assert(
			await page.evaluate(
				() => document.documentElement.scrollWidth <= innerWidth + 2,
			),
		);
		if (media)
			await page.screenshot({
				path: join(media, `monitors-${engine}-${width}.png`),
			});
	}
	stage("historical result and browser history");
	await page.goto(runA);
	await page.getByText(/Пригодных переиспользовано 0, рассчитано 3/).waitFor();
	await page.goBack();
	assert.equal(page.url(), runB);
	await page.goForward();
	assert.equal(page.url(), runA);
	stage("revoke visible result");
	await mode("revoked");
	await page
		.getByRole("link", { name: "Решения и доказательства PR-22" })
		.waitFor({ state: "detached", timeout: 15000 });
	await mode("ready");
	async function compare(result, dates, complete, second = result) {
		await page.goto(result);
		stage("period link");
		await page.getByRole("link", { name: "Сравнить периоды" }).press("Enter");
		for (const i of [1, 2]) {
			const id = new URL(i === 1 ? result : second).searchParams.get(
				"monitorRun",
			);
			stage("period selection " + i);
			await page
				.getByRole("combobox", { name: "Запуск " + i, exact: true })
				.selectOption(id);
			await page.getByLabel("Начало " + i).fill(dates[i - 1]);
			await page.getByLabel("Конец " + i).fill(dates[i]);
		}
		stage("period preview");
		await page
			.getByRole("button", { name: "Проверить сравнение" })
			.press("Enter");
		const state = complete
			? /п.п. · изменение числа отметок/
			: /Общая динамика недоступна/;
		await page.getByText(state).waitFor();
		stage("period publish");
		await page
			.getByRole("button", { name: /Сохранить сравнение/ })
			.press("Enter");
		await page.waitForURL((u) => u.searchParams.get("compare") !== "new");
		stage("saved period");
		await page.getByText(state).waitFor();
		if (!complete)
			await page
				.getByText("Полный охват источника не заявлен.")
				.first()
				.waitFor();
		return page.url();
	}
	stage("limited period and open tab");
	const dependent = await compare(
		runB,
		["2026-09-01", "2026-10-01", "2026-11-01"],
		false,
	);
	const tab = await page.context().newPage();
	await tab.goto(dependent);
	await tab.getByText(/Общая динамика недоступна/).waitFor();
	stage("revoke only A on active v1");
	await page.goto(runB);
	const evidence = page.getByRole("link", {
		name: "Решения и доказательства PR-22",
	});
	await evidence.waitFor();
	const open = await page.context().newPage();
	await open.goto(monitor);
	await open.getByText(/Новой поставки нет/).waitFor();
	await mode("monitor_a_denied");
	await page.bringToFront();
	await page.getByText(/Объект или файл недоступен/).waitFor();
	assert.equal(await evidence.count(), 0);
	assert.equal(await page.getByText(/Пригодных переиспользовано/).count(), 0);
	await tab.bringToFront();
	await tab.getByRole("alert").waitFor({ timeout: 15000 });
	assert.equal(await tab.getByText(/Общая динамика недоступна/).count(), 0);
	await tab.reload();
	await tab.getByRole("alert").waitFor();
	await tab.close();
	const checkTab = async (tab) => {
		const delivery = tab.getByLabel("Поставка", { exact: true });
		await delivery.selectOption(b);
		await tab.getByLabel("Предыдущий результат").selectOption("");
		assert.equal(
			await tab.getByRole("link", { name: /^Завершён ·/ }).count(),
			0,
		);
		return {
			newDelivery: await tab.getByText(/Доступна новая поставка/).isVisible(),
			enabled: await tab
				.getByRole("button", { name: "Проверить поставку" })
				.isEnabled(),
			guidance: await tab.getByText(/Для независимого расчёта/).isVisible(),
		};
	};
	stage("focused and fresh v1 without A");
	await open.bringToFront();
	await open
		.getByRole("link", { name: /^Завершён ·/ })
		.first()
		.waitFor({ state: "detached" });
	const focused = await checkTab(open);
	await open.close();
	await page.goto(monitor);
	const fresh = await checkTab(page);
	const params = new URL(runB).searchParams;
	const status = await page.evaluate(
		async ({ path, body }) => {
			const response = await fetch(path, {
				method: "POST",
				headers: { "Content-Type": "application/json", "X-RS-CSRF": "1" },
				body: JSON.stringify({ ...body, idempotency_key: crypto.randomUUID() }),
			});
			return response.status;
		},
		{
			path:
				aspects.replace(/aspects$/, "monitors/") +
				params.get("monitor") +
				"/runs",
			body: {
				source_id: fixture.s,
				version_id: params.get("monitorVersion"),
				snapshot_id: b,
				parent_run_id: null,
			},
		},
	);
	console.log(JSON.stringify({ engine, focused, fresh, status }));
	await mode("monitor_independent");
	stage("explicit revision and independent B");
	await page.getByRole("button", { name: "Сохранить редакцию" }).press("Enter");
	await page
		.getByRole("heading", { name: "Очередь · " + engine + " · v2" })
		.waitFor();
	await run(b);
	await page.getByText(/Пригодных переиспользовано 0, рассчитано 6/).waitFor();
	await mode("ready");
	stage("restored period and complete publication windows");
	await page.goto(dependent);
	await page.getByText(/Общая динамика недоступна/).waitFor();
	const early = await run(fixture.periodSnapshot);
	const full = await compare(
		early,
		["2025-01-01", "2025-02-01", "2025-03-01"],
		true,
	);
	await page.getByRole("heading", { name: /из 1 .*из 3/ }).waitFor();
	for (const width of [320, 390, 1366, 1920]) {
		await page.setViewportSize({ width, height: 800 });
		assert(
			await page.evaluate(
				() => document.documentElement.scrollWidth <= innerWidth + 2,
			),
		);
		if (media)
			await page.screenshot({
				path: join(media, "period-" + engine + "-" + width + ".png"),
			});
	}
	for (const n of [1, 3]) {
		stage("period evidence " + n);
		await page
			.getByRole("link", { name: "Все в окне · " + n, exact: true })
			.press("Enter");
		await page.getByRole("article").first().waitFor();
		assert.equal(await page.getByRole("article").count(), n);
		stage("period back " + n);
		await page.goBack();
		await page.getByText(/п.п. · изменение числа отметок/).waitFor();
		assert.equal(page.url(), full);
		stage("period forward " + n);
		await page.goForward();
		await page
			.getByRole("link", { name: "Вернуться к сравнению" })
			.press("Enter");
		await page.getByText(/п.п. · изменение числа отметок/).waitFor();
	}
	assert(
		await page.evaluate(() => !localStorage.length && !sessionStorage.length),
	);
	stage("older A remains selectable while B is processed");
	await page.goto(monitor);
	const delivery = page.getByLabel("Поставка", { exact: true });
	const check = page.getByRole("button", { name: "Проверить поставку" });
	await delivery.selectOption(a);
	assert(await check.isEnabled());
	const manual = await page
		.getByLabel("Предыдущий результат")
		.locator("option")
		.evaluateAll((opts) => opts.map((x) => x.value));
	assert.deepEqual(manual, [
		"auto",
		"",
		new URL(early).searchParams.get("monitorRun"),
	]);
	await delivery.selectOption(b);
	assert(await check.isDisabled());
	await page.goto(runB);
	await page.getByText(/Пригодных переиспользовано 2, рассчитано 4/).waitFor();
	stage("new version and archive");
	await page.goto(monitor);
	const custom = await saveAspect({
		...fixture.monitorDefinition,
		name: "Свой аспект " + engine,
	});
	await page.reload();
	await page
		.getByLabel("Сохранённый аспект")
		.selectOption(custom.aspect_id + "/" + custom.version_id);
	await page.getByRole("button", { name: "Сохранить редакцию" }).press("Enter");
	await page
		.getByRole("heading", { name: "Очередь · " + engine + " · v3" })
		.waitFor();
	await page
		.getByText(/Определение не поддерживается/)
		.first()
		.waitFor();
	assert(
		await page.getByRole("button", { name: "Проверить поставку" }).isDisabled(),
	);
	await page
		.getByRole("button", { name: "Архивировать монитор" })
		.press("Enter");
	await page.getByText(/В архиве\. Последняя/).waitFor();
}

// Synthetic PR-02 keys A:r1 and B:r4 are positive before seeing any predictions.
// Keep B's anonymous positive disputed to exercise the unresolved denominator.
async function checkHandover(page, original, stage) {
	for (const side of [1, 2]) {
		stage(`handover missed ${side}`);
		await page.goto(original);
		const section = page.getByRole("region", { name: `Окно ${side}` });
		await section
			.getByRole("link", { name: "Без отметки жалобы · 3" })
			.press("Enter");
		const rows = page.getByRole("article");
		await rows.nth(2).waitFor();
		const byDate = async (date) => {
			const row = rows.filter({ hasText: date });
			const id = (await row.textContent()).match(/Версия ([a-f0-9-]{36})/)[1];
			return { id, text: await row.locator("blockquote").textContent() };
		};
		const positive = await byDate(side === 1 ? "2026-09-08" : "2026-10-03");
		const disputed = side === 2 ? await byDate("2026-10-10") : null;
		await page.getByRole("link", { name: "Вернуться к сравнению" }).click();
		await section.getByRole("link", { name: /^Запуск / }).click();
		await page
			.getByRole("link", { name: "Решения и доказательства PR-22" })
			.click();
		await page
			.getByRole("link", { name: "Ручная проверка", exact: true })
			.click();
		const human = page.getByRole("region", { name: "Ручная проверка" });
		for (const item of [positive, disputed].filter(Boolean)) {
			stage(item === positive ? "correct exact version" : "leave disputed");
			await human
				.getByRole("list", { name: "Версии для проверки" })
				.getByRole("link", { name: new RegExp(item.id) })
				.click();
			const form = human.getByRole("form", { name: "Решение человека" });
			assert.equal(await form.locator("blockquote").textContent(), item.text);
			await form
				.getByLabel("Действие")
				.selectOption(item === positive ? "correct" : "dispute");
			if (item === positive) {
				await form.getByLabel("Исход человека").selectOption("complaint");
				await form.getByLabel("Начало 1").fill("0");
				await form
					.getByLabel("Конец 1")
					.fill(String(Array.from(item.text).length));
				assert.equal(
					await form.getByLabel("Предпросмотр цитаты 1").textContent(),
					item.text,
				);
			}
			const reason =
				item === positive
					? "Тест PR-02 · ожидание после готовности"
					: "Тест PR-02 · нужен второй проверяющий";
			await form.getByLabel("Причина проверки").fill(reason);
			await form.getByRole("button", { name: "Сохранить решение" }).click();
			await human
				.getByRole("list", { name: "История решений" })
				.getByText(reason)
				.waitFor();
			await human.getByRole("link", { name: "Очередь проверки" }).click();
		}
		stage(`freeze handover review ${side}`);
		await human.getByRole("link", { name: "Сохранённые редакции" }).click();
		await human
			.getByRole("button", { name: "Зафиксировать проверенную редакцию" })
			.click();
		await human
			.getByRole("heading", { name: "По меткам человека жалоб — 1" })
			.waitFor();
	}
}
