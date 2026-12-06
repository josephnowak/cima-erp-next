frappe.pages["conciliacion-bancos"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: "Conciliación Bancaria",
		single_column: true,
	});
	new CimaConciliacionBancosPage(page, wrapper);
};

class CimaConciliacionBancosPage {
	constructor(page, wrapper) {
		this.page = page;
		this.wrapper = $(wrapper);
		this.data = null;
		const now = new Date();
		const monday = new Date(now);
		const day = monday.getDay();
		monday.setDate(monday.getDate() + (day === 0 ? -6 : 1 - day));
		const sunday = new Date(monday);
		sunday.setDate(sunday.getDate() + 6);
		const iso = (d) =>
			`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

		this.filters = {
			from_date: iso(monday),
			to_date: iso(sunday),
			date_basis: "receipt_date",
			destination_bank: "",
			status_filter: "all",
			search: "",
		};
		this.renderShell();
		this.bindEvents();
		this.loadDashboard();
	}

	formatBs(amount) {
		return `Bs. ${Number(amount || 0).toLocaleString("es-VE", {
			minimumFractionDigits: 2,
			maximumFractionDigits: 2,
		})}`;
	}

	formatUsd(amount) {
		return `$${Number(amount || 0).toLocaleString("en-US", {
			minimumFractionDigits: 2,
			maximumFractionDigits: 2,
		})}`;
	}

	buildExportQuery() {
		const params = new URLSearchParams();
		Object.entries(this.filters).forEach(([k, v]) => {
			if (v !== undefined && v !== null && String(v).trim() !== "") {
				params.set(k, String(v).trim());
			}
		});
		return params.toString();
	}

	renderShell() {
		const html = `
			<div class="cima-rec-shell">
				<div class="cima-rec-hero">
					<div>
						<h2>🏦 Conciliación Bancaria Semanal — Cima Electronic</h2>
						<p>Listado maestro de ingresos agrupados por cuenta bancaria (1 transferencia = 1 fila). Cruza fecha del pago, referencia, monto exacto y capture contra el estado de cuenta.</p>
					</div>
					<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
						<button type="button" class="btn btn-sm btn-default" data-action="go-notes">Notas de Entrega</button>
						<button type="button" class="btn btn-sm btn-default" data-action="go-commissions">Comisiones Cima</button>
						<button type="button" class="btn btn-sm btn-default" data-action="backfill" title="Importa pagos previos registrados en Notas de Entrega">🔄 Importar Históricos</button>
						<button type="button" class="btn btn-sm btn-success" data-action="download-pdf">🖨️ PDF por Banco</button>
						<button type="button" class="btn btn-sm btn-info" data-action="download-csv">📊 Exportar CSV</button>
						<button type="button" class="btn btn-sm btn-primary" data-action="refresh">Actualizar</button>
					</div>
				</div>

				<div class="cima-rec-card">
					<div class="cima-rec-filters">
						<div>
							<label class="small text-muted">Desde</label>
							<input type="date" id="rec-from" class="form-control input-sm" value="${this.filters.from_date}" />
						</div>
						<div>
							<label class="small text-muted">Hasta</label>
							<input type="date" id="rec-to" class="form-control input-sm" value="${this.filters.to_date}" />
						</div>
						<div>
							<label class="small text-muted">Filtrar fecha por</label>
							<select id="rec-basis" class="form-control input-sm">
								<option value="receipt_date" selected>Fecha real del pago (Capture)</option>
								<option value="registered_at">Fecha de registro en sistema</option>
							</select>
						</div>
						<div>
							<label class="small text-muted">Banco / Cuenta Receptora</label>
							<select id="rec-bank" class="form-control input-sm">
								<option value="">Todos los bancos</option>
							</select>
						</div>
						<div>
							<label class="small text-muted">Estado de Conciliación</label>
							<select id="rec-status" class="form-control input-sm">
								<option value="all" selected>Todos</option>
								<option value="pending">Por conciliar</option>
								<option value="reconciled">Conciliados</option>
							</select>
						</div>
						<div>
							<label class="small text-muted">Buscar (Ref / Cliente / Vendedor)</label>
							<input type="text" id="rec-search" class="form-control input-sm" placeholder="Referencia, cliente, nota..." />
						</div>
					</div>
					<div class="mt-2" style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
						<span class="small text-muted" style="margin-right:4px;">Cortes rápidos:</span>
						<button type="button" class="btn btn-xs btn-default" data-preset="this-week">Esta semana</button>
						<button type="button" class="btn btn-xs btn-default" data-preset="last-week">Semana pasada</button>
						<button type="button" class="btn btn-xs btn-default" data-preset="this-month">Este mes</button>
						<button type="button" class="btn btn-xs btn-default" data-preset="all-time">Todo el historial</button>
					</div>
				</div>

				<div class="cima-rec-kpis" id="rec-kpis"></div>
				<div class="cima-rec-banks-grid" id="rec-banks-grid"></div>
				<div id="rec-tables-container">
					<div class="cima-rec-card text-center text-muted p-4">Cargando conciliación bancaria...</div>
				</div>
			</div>
		`;
		this.wrapper.find(".layout-main-section").html(html);
	}

	bindEvents() {
		const root = this.wrapper;
		root.on("click", "[data-action='go-notes']", () => frappe.set_route("notas-entrega"));
		root.on("click", "[data-action='go-commissions']", () => frappe.set_route("comisiones-cima"));
		root.on("click", "[data-action='refresh']", () => this.loadDashboard());

		root.on("click", "[data-action='download-pdf']", () => {
			const url = `/api/method/cima_ve.api.reconciliation.download_reconciliation_pdf?${this.buildExportQuery()}`;
			const fname = `Conciliacion_Bancaria_${this.filters.from_date || "inicio"}_${this.filters.to_date || "hoy"}.pdf`;
			if (window.CimaViewer && typeof window.CimaViewer.openPdfUrl === "function") {
				window.CimaViewer.openPdfUrl({ url, title: "Conciliación Bancaria Semanal", filename: fname });
			} else {
				window.open(url, "_blank");
			}
		});

		root.on("click", "[data-action='download-csv']", () => {
			const url = `/api/method/cima_ve.api.reconciliation.download_reconciliation_csv?${this.buildExportQuery()}`;
			const fname = `Conciliacion_Bancaria_${this.filters.from_date || "inicio"}_${this.filters.to_date || "hoy"}.csv`;
			if (window.CimaViewer && typeof window.CimaViewer.downloadFile === "function") {
				window.CimaViewer.downloadFile(url, fname);
			} else {
				window.open(url, "_blank");
			}
		});

		root.on("click", "[data-action='backfill']", () => {
			frappe.confirm(
				"¿Importar los pagos históricos ya registrados en Notas de Entrega que aún no aparecen en Conciliación Bancaria? (No duplica registros ya existentes).",
				() => {
					frappe.call({
						method: "cima_ve.api.reconciliation.backfill_historical_payment_receipts",
						freeze: true,
						freeze_message: "Importando pagos históricos...",
						callback: (r) => {
							if (r.message && r.message.ok) {
								frappe.show_alert({
									message: `Se importaron ${r.message.created || 0} registro(s) de ingreso históricos.`,
									indicator: "green",
								});
								this.loadDashboard();
							}
						},
					});
				}
			);
		});

		root.on("change", "#rec-from, #rec-to, #rec-basis, #rec-bank, #rec-status", () => {
			this.filters.from_date = root.find("#rec-from").val() || "";
			this.filters.to_date = root.find("#rec-to").val() || "";
			this.filters.date_basis = root.find("#rec-basis").val() || "receipt_date";
			this.filters.destination_bank = root.find("#rec-bank").val() || "";
			this.filters.status_filter = root.find("#rec-status").val() || "all";
			this.loadDashboard();
		});

		let searchTimer = null;
		root.on("input", "#rec-search", (e) => {
			clearTimeout(searchTimer);
			searchTimer = setTimeout(() => {
				this.filters.search = $(e.target).val() || "";
				this.loadDashboard();
			}, 300);
		});

		root.on("click", "[data-preset]", (e) => {
			const preset = $(e.currentTarget).attr("data-preset");
			const now = new Date();
			const iso = (d) =>
				`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
			const day = now.getDay();
			const mon = new Date(now);
			mon.setDate(mon.getDate() + (day === 0 ? -6 : 1 - day));
			let fromStr = "";
			let toStr = "";
			if (preset === "this-week") {
				const sun = new Date(mon);
				sun.setDate(sun.getDate() + 6);
				fromStr = iso(mon);
				toStr = iso(sun);
			} else if (preset === "last-week") {
				const f = new Date(mon);
				const t = new Date(mon);
				f.setDate(f.getDate() - 7);
				t.setDate(t.getDate() - 1);
				fromStr = iso(f);
				toStr = iso(t);
			} else if (preset === "this-month") {
				fromStr = iso(new Date(now.getFullYear(), now.getMonth(), 1));
				toStr = iso(new Date(now.getFullYear(), now.getMonth() + 1, 0));
			}
			this.filters.from_date = fromStr;
			this.filters.to_date = toStr;
			root.find("#rec-from").val(fromStr);
			root.find("#rec-to").val(toStr);
			this.loadDashboard();
		});

		root.on("click", "[data-bank-tile]", (e) => {
			const bank = $(e.currentTarget).attr("data-bank-tile") || "";
			this.filters.destination_bank = this.filters.destination_bank === bank ? "" : bank;
			root.find("#rec-bank").val(this.filters.destination_bank);
			this.loadDashboard();
		});

		root.on("change", "[data-toggle-reconciled]", (e) => {
			const el = $(e.currentTarget);
			const receiptName = el.attr("data-toggle-reconciled");
			const checked = el.is(":checked") ? 1 : 0;
			el.prop("disabled", true);
			frappe.call({
				method: "cima_ve.api.reconciliation.toggle_receipt_reconciled",
				args: { receipt_name: receiptName, reconciled: checked },
				callback: (r) => {
					el.prop("disabled", false);
					if (r.message && r.message.ok) {
						frappe.show_alert({
							message: checked
								? `${receiptName} marcado como Conciliado en banco.`
								: `${receiptName} devuelto a Por conciliar.`,
							indicator: checked ? "green" : "orange",
						});
						this.loadDashboard();
					}
				},
				error: () => {
					el.prop("disabled", false);
					el.prop("checked", !checked);
				},
			});
		});

		root.on("click", "[data-edit-receipt]", (e) => {
			const name = $(e.currentTarget).attr("data-edit-receipt");
			const receipt = (this.data?.receipts || []).find((r) => r.name === name);
			if (receipt) this.openEditReceiptDialog(receipt);
		});
	}

	loadDashboard() {
		this.wrapper
			.find("#rec-tables-container")
			.html('<div class="cima-rec-card text-center text-muted p-4">Cargando operaciones bancarias...</div>');
		frappe.call({
			method: "cima_ve.api.reconciliation.get_reconciliation_dashboard",
			args: this.filters,
			callback: (r) => {
				if (!r.message) {
					this.wrapper
						.find("#rec-tables-container")
						.html('<div class="cima-rec-card text-center text-danger p-4">No se pudo cargar la conciliación bancaria.</div>');
					return;
				}
				this.data = r.message;
				this.renderBankFilter();
				this.renderKpis();
				this.renderBankTiles();
				this.renderTables();
			},
			error: () => {
				this.wrapper
					.find("#rec-tables-container")
					.html('<div class="cima-rec-card text-center text-danger p-4">Error al consultar Conciliación Bancaria. Verifica permisos.</div>');
			},
		});
	}

	renderBankFilter() {
		const sel = this.wrapper.find("#rec-bank");
		const cur = this.filters.destination_bank || "";
		const banks = this.data?.config?.destination_banks || [];
		const opts = [`<option value="">Todos los bancos</option>`].concat(
			banks.map((b) => `<option value="${frappe.utils.escape_html(b)}">${frappe.utils.escape_html(b)}</option>`)
		);
		sel.html(opts.join("")).val(cur);
	}

	renderKpis() {
		const t = this.data?.totals || {};
		const dupStyle = Number(t.duplicate_count || 0) > 0 ? "border-left-color:#dc2626;" : "border-left-color:#64748b;";
		this.wrapper.find("#rec-kpis").html(`
			<div class="cima-rec-kpi" style="border-left-color:#0f172a;">
				<div class="cima-rec-kpi-label">Operaciones del Corte</div>
				<div class="cima-rec-kpi-val">${t.total_count || 0}</div>
				<div class="cima-rec-kpi-sub">${t.banks_count || 0} cuenta(s) con movimiento</div>
			</div>
			<div class="cima-rec-kpi" style="border-left-color:#16a34a;">
				<div class="cima-rec-kpi-label">Conciliadas en Banco</div>
				<div class="cima-rec-kpi-val" style="color:#15803d;">${t.reconciled_count || 0}</div>
				<div class="cima-rec-kpi-sub">Pendientes por verificar: <strong>${t.pending_count || 0}</strong></div>
			</div>
			<div class="cima-rec-kpi" style="border-left-color:#0d9488;">
				<div class="cima-rec-kpi-label">Total Ingresos (Equiv. USD)</div>
				<div class="cima-rec-kpi-val" style="color:#0f766e;">${this.formatUsd(t.total_usd || 0)}</div>
				<div class="cima-rec-kpi-sub">Suma de todas las cuentas del filtro</div>
			</div>
			<div class="cima-rec-kpi" style="border-left-color:#2563eb;">
				<div class="cima-rec-kpi-label">Total Recibido en Bolívares</div>
				<div class="cima-rec-kpi-val" style="color:#1d4ed8;">${this.formatBs(t.total_ves || 0)}</div>
				<div class="cima-rec-kpi-sub">Operaciones registradas en moneda VES</div>
			</div>
			<div class="cima-rec-kpi" style="${dupStyle}">
				<div class="cima-rec-kpi-label">Referencias Duplicadas</div>
				<div class="cima-rec-kpi-val" style="color:${Number(t.duplicate_count || 0) > 0 ? "#dc2626" : "#475569"};">${t.duplicate_count || 0}</div>
				<div class="cima-rec-kpi-sub">${Number(t.duplicate_count || 0) > 0 ? "Revisar alertas en rojo" : "Sin duplicados detectados"}</div>
			</div>
		`);
	}

	renderBankTiles() {
		const groups = this.data?.by_bank || [];
		const grid = this.wrapper.find("#rec-banks-grid");
		if (!groups.length) {
			grid.html("");
			return;
		}
		const activeBank = this.filters.destination_bank || "";
		grid.html(
			groups
				.map((g) => {
					const isActive = activeBank === g.destination_bank;
					const vesLine = Number(g.total_ves || 0) > 0 ? `<div class="small" style="color:#1d4ed8;font-weight:700;">${this.formatBs(g.total_ves)}</div>` : "";
					const dupBadge = Number(g.duplicate_count || 0) > 0 ? `<span class="cima-rec-badge-dup">⚠️ ${g.duplicate_count} dup.</span>` : "";
					return `
						<button type="button" class="cima-rec-bank-tile ${isActive ? "active" : ""}" data-bank-tile="${frappe.utils.escape_html(g.destination_bank)}">
							<div class="cima-rec-bank-name">
								<span>${frappe.utils.escape_html(g.destination_bank)}</span>
								<span class="label label-default">${g.count} op.</span>
							</div>
							<div class="cima-rec-bank-amounts">${this.formatUsd(g.total_usd)}</div>
							${vesLine}
							<div class="cima-rec-bank-meta">
								<span>✅ ${g.reconciled_count} conc. · ⏳ ${g.pending_count} pend.</span>
								${dupBadge}
							</div>
						</button>
					`;
				})
				.join("")
		);
	}

	renderTables() {
		const groups = this.data?.by_bank || [];
		const box = this.wrapper.find("#rec-tables-container");
		if (!groups.length) {
			box.html(`
				<div class="cima-rec-card text-center text-muted p-4">
					<p class="mb-2">No hay operaciones de ingreso registradas para los filtros seleccionados.</p>
					<p class="small mb-0">Si deseas cargar los pagos históricos previos de Notas de Entrega, haz clic en <strong>🔄 Importar Históricos</strong> o selecciona <strong>Todo el historial</strong>.</p>
				</div>
			`);
			return;
		}

		const safeUrl = (url) => {
			const href = String(url || "").trim();
			const isLocal = href.startsWith("/") && !href.startsWith("//") && !href.includes("\\");
			const isHttp = /^https?:\/\/[^\\/?#\s]+(?:[/?#][^\s]*)?$/i.test(href);
			return href && !/[\u0000-\u001f\u007f]/.test(href) && (isLocal || isHttp) ? href : "";
		};

		const html = groups
			.map((g) => {
				const rowsHtml = (g.receipts || [])
					.map((r) => {
						const isRec = Boolean(Number(r.reconciled || 0));
						const isDup = Boolean(r.is_duplicate_reference);
						const rowCls = isDup ? "cima-rec-row-dup" : isRec ? "cima-rec-row-reconciled" : "";
						const curr = String(r.currency_original || "USD").toUpperCase();
						const origAmt = Number(r.amount_original || 0);
						const usdAmt = Number(r.amount_usd || 0);
						const amtHtml =
							curr === "VES" && origAmt > 0
								? `<strong>${this.formatBs(origAmt)}</strong><div class="small text-muted">(${this.formatUsd(usdAmt)})</div>`
								: `<strong>${this.formatUsd(usdAmt)}</strong>`;
						const proofHref = safeUrl(r.screenshot_url);
						const proofLink = proofHref
							? `<a href="${frappe.utils.escape_html(proofHref)}" data-cima-capture-url="${frappe.utils.escape_html(proofHref)}" data-cima-title="Capture ${frappe.utils.escape_html(r.name || "")} (${frappe.utils.escape_html(r.destination_bank || "")})" class="btn btn-xs btn-default">📎 Capture</a>`
							: `<span class="text-muted small">Sin capture</span>`;
						const badges = [
							Number(r.seller_verified || 0) ? `<span class="cima-rec-badge-ok" title="Vendedor confirmó banco, fecha, referencia y monto">✓ Verif.</span>` : "",
							Number(r.ai_extracted || 0) ? `<span class="cima-rec-badge-ai" title="Pre-llenado por IA">✨ IA</span>` : "",
						]
							.filter(Boolean)
							.join(" ");
						const regShort = String(r.registered_at || "").slice(0, 16);
						const dupBadge = isDup ? `<div class="mt-1"><span class="cima-rec-badge-dup">⚠️ DUPLICADA (${r.duplicate_count}x)</span></div>` : "";
						const notesBadge = r.reconcile_notes
							? `<div class="small text-muted mt-1">📝 ${frappe.utils.escape_html(r.reconcile_notes)}</div>`
							: "";
						const recMeta = isRec && r.reconciled_by
							? `<div class="small text-success" style="font-size:10px;">${frappe.utils.escape_html(String(r.reconciled_at || "").slice(0, 10))}</div>`
							: "";

						return `
							<tr class="${rowCls}">
								<td class="text-center" style="vertical-align:middle;">
									<input type="checkbox" class="cima-rec-check" data-toggle-reconciled="${frappe.utils.escape_html(r.name)}" ${isRec ? "checked" : ""} title="Marcar como conciliado en banco" />
									${recMeta}
								</td>
								<td>
									<strong>${frappe.utils.escape_html(r.receipt_date || "")}</strong>
									<div class="small text-muted" title="Fecha y hora de registro en sistema">Reg: ${frappe.utils.escape_html(regShort)}</div>
									<div class="small text-muted">${frappe.utils.escape_html(r.name || "")}</div>
								</td>
								<td>
									<strong>${frappe.utils.escape_html(r.sender_bank || "—")}</strong>
									<div class="small text-muted">${frappe.utils.escape_html(r.payment_method || "")}</div>
								</td>
								<td>
									<code>${frappe.utils.escape_html(r.reference || "—")}</code>
									${dupBadge}
								</td>
								<td class="text-right">${amtHtml}</td>
								<td>
									<strong>${frappe.utils.escape_html(r.customer_name || r.customer || "")}</strong>
									<div class="small text-muted">Vend: ${frappe.utils.escape_html(r.seller_name || r.seller_user || "—")}</div>
									${r.delivery_notes_summary ? `<div class="small text-muted" style="font-size:11px;">Notas: ${frappe.utils.escape_html(r.delivery_notes_summary)}</div>` : ""}
									${notesBadge}
								</td>
								<td>
									<div style="display:flex;gap:4px;flex-wrap:wrap;align-items:center;">
										${proofLink}
										<button type="button" class="btn btn-xs btn-default" data-edit-receipt="${frappe.utils.escape_html(r.name)}" title="Corregir banco, fecha, referencia o monto">✏️</button>
									</div>
									<div class="mt-1">${badges}</div>
								</td>
							</tr>
						`;
					})
					.join("");

				const vesHeader = Number(g.total_ves || 0) > 0 ? ` · <span style="color:#1d4ed8;">${this.formatBs(g.total_ves)}</span>` : "";
				return `
					<div class="cima-rec-card">
						<div class="d-flex justify-content-between align-items-center flex-wrap mb-2" style="gap:10px;">
							<div>
								<h4 style="margin:0;font-weight:800;">🏦 ${frappe.utils.escape_html(g.destination_bank)}</h4>
								<div class="small text-muted">
									${g.count} operación(es) · <span class="text-success font-weight-bold">${g.reconciled_count} conciliada(s)</span> · <span class="text-warning font-weight-bold">${g.pending_count} pendiente(s)</span>
									${Number(g.duplicate_count || 0) > 0 ? ` · <span class="text-danger font-weight-bold">⚠️ ${g.duplicate_count} duplicada(s)</span>` : ""}
								</div>
							</div>
							<div style="font-size:16px;font-weight:800;color:#0f766e;">
								${this.formatUsd(g.total_usd)}${vesHeader}
							</div>
						</div>
						<div class="table-responsive">
							<table class="table table-bordered table-hover table-sm mb-0" style="font-size:12.5px;">
								<thead>
									<tr>
										<th class="text-center" style="width:62px;">Banco ✓</th>
										<th>Fecha Pago / Registro</th>
										<th>Banco Emisor / Método</th>
										<th>Referencia</th>
										<th class="text-right">Monto</th>
										<th>Cliente / Vendedor / Notas</th>
										<th style="width:130px;">Soporte</th>
									</tr>
								</thead>
								<tbody>${rowsHtml}</tbody>
							</table>
						</div>
					</div>
				`;
			})
			.join("");

		box.html(html);
	}

	openEditReceiptDialog(receipt) {
		const banks = this.data?.config?.destination_banks || [];
		const d = new frappe.ui.Dialog({
			title: `Editar Ingreso Bancario — ${receipt.name}`,
			fields: [
				{
					label: "Banco / Cuenta Receptora",
					fieldname: "destination_bank",
					fieldtype: "Select",
					options: banks.join("\n"),
					default: receipt.destination_bank || "",
					reqd: 1,
				},
				{
					label: "Banco Emisor",
					fieldname: "sender_bank",
					fieldtype: "Data",
					default: receipt.sender_bank || "",
				},
				{
					label: "Fecha real del pago (Capture)",
					fieldname: "receipt_date",
					fieldtype: "Date",
					default: receipt.receipt_date || "",
					reqd: 1,
				},
				{
					label: "Número de Referencia Exacto",
					fieldname: "reference",
					fieldtype: "Data",
					default: receipt.reference || "",
				},
				{
					label: "Monto exacto del capture",
					fieldname: "amount_original",
					fieldtype: "Float",
					default: Number(receipt.amount_original || receipt.amount_usd || 0),
				},
				{
					label: "Moneda del capture",
					fieldname: "currency_original",
					fieldtype: "Select",
					options: "VES\nUSD",
					default: receipt.currency_original || "USD",
				},
				{
					label: "Nota de conciliación (Administración)",
					fieldname: "reconcile_notes",
					fieldtype: "Small Text",
					default: receipt.reconcile_notes || "",
				},
			],
			primary_action_label: "Guardar Cambios",
			primary_action: (values) => {
				frappe.call({
					method: "cima_ve.api.reconciliation.update_receipt_details",
					args: {
						receipt_name: receipt.name,
						destination_bank: values.destination_bank,
						sender_bank: values.sender_bank || "",
						receipt_date: values.receipt_date,
						reference: values.reference || "",
						amount_original: values.amount_original,
						currency_original: values.currency_original,
						reconcile_notes: values.reconcile_notes || "",
					},
					freeze: true,
					freeze_message: "Guardando cambios...",
					callback: (r) => {
						if (r.message && r.message.ok) {
							d.hide();
							frappe.show_alert({ message: `${receipt.name} actualizado.`, indicator: "green" });
							this.loadDashboard();
						}
					},
				});
			},
		});
		d.show();
	}
}
