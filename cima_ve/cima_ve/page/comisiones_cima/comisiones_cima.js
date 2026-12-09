frappe.pages["comisiones-cima"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: "Comisiones Cima",
		single_column: true,
	});
	new CimaComisionesPage(page, wrapper);
};

class CimaComisionesPage {
	constructor(page, wrapper) {
		this.page = page;
		this.wrapper = $(wrapper);
		this.data = null;
		this.activeTab = "por-pagar";
		const now = new Date();
		const monday = new Date(now);
		const day = monday.getDay();
		const diffToMon = (day === 0 ? -6 : 1 - day);
		monday.setDate(monday.getDate() + diffToMon);
		const sunday = new Date(monday);
		sunday.setDate(sunday.getDate() + 6);
		const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

		this.filters = {
			from_date: iso(monday),
			to_date: iso(sunday),
			seller: "",
			include_prior_unsettled: 1,
			month: `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`,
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

	isCashMethod(method) {
		const low = String(method || "").trim().toLowerCase();
		return low.includes("efectivo") || /\bcash\b/.test(low);
	}

	renderShell() {
		const html = `
			<div class="cima-com-shell">
				<div class="cima-com-hero">
					<div>
						<h2>Control de Comisiones Semanales y Avances</h2>
						<p>Liquida comisiones únicamente de pagos recibidos al 100%, controla avances descontables y genera gastos y borradores contables automáticamente.</p>
					</div>
					<div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
						<button type="button" class="btn btn-sm btn-default" data-action="go-notes">Notas de Entrega</button>
						<button type="button" class="btn btn-sm btn-default" data-action="go-reconciliation">🏦 Conciliación Bancaria</button>
						<button type="button" class="btn btn-sm btn-default" data-action="go-bills">Gastos Cima</button>
						<button type="button" class="btn btn-sm btn-warning" data-action="new-advance">⚡ Registrar Avance</button>
						<button type="button" class="btn btn-sm btn-primary" data-action="refresh">Actualizar</button>
					</div>
				</div>

				<div class="cima-com-card">
					<div class="cima-com-filters">
						<div>
							<label class="small text-muted">Cobrado desde</label>
							<input type="date" id="com-from" class="form-control input-sm" value="${this.filters.from_date}" />
						</div>
						<div>
							<label class="small text-muted">Cobrado hasta</label>
							<input type="date" id="com-to" class="form-control input-sm" value="${this.filters.to_date}" />
						</div>
						<div>
							<label class="small text-muted">Vendedor</label>
							<select id="com-seller" class="form-control input-sm"><option value="">Todos</option></select>
						</div>
						<div>
							<label class="small text-muted">Mes (Historial)</label>
							<input type="month" id="com-month" class="form-control input-sm" value="${this.filters.month}" />
						</div>
						<div style="display:flex;gap:6px;flex-wrap:wrap;">
							<button type="button" class="btn btn-xs btn-default" data-preset="this-week">Esta semana</button>
							<button type="button" class="btn btn-xs btn-default" data-preset="last-week">Semana pasada</button>
							<button type="button" class="btn btn-xs btn-default" data-preset="this-month">Este mes</button>
						</div>
					</div>
					<div class="mt-2">
						<label class="small" style="cursor:pointer;font-weight:600;margin:0;">
							<input type="checkbox" id="com-include-prior" checked />
							Incluir notas cobradas al 100% de semanas anteriores que aún no se han liquidado al vendedor
						</label>
					</div>
				</div>

				<div class="cima-com-kpis" id="com-kpis"></div>

				<div class="cima-com-tabs">
					<button type="button" class="cima-com-tab active" data-tab="por-pagar">1. Por Pagar (Liquidación Semanal)</button>
					<button type="button" class="cima-com-tab" data-tab="futuras">2. Pendientes a Futuro (Clientes deben)</button>
					<button type="button" class="cima-com-tab" data-tab="historial">3. Historial Pagado y Acumulado Mensual</button>
					<button type="button" class="cima-com-tab" data-tab="equipo">4. Cuenta por Cobrar Equipo (Avances y Compras)</button>
				</div>

				<div id="com-tab-por-pagar"></div>
				<div id="com-tab-futuras" style="display:none;"></div>
				<div id="com-tab-historial" style="display:none;"></div>
				<div id="com-tab-equipo" style="display:none;"></div>
			</div>
		`;
		this.wrapper.find(".layout-main-section").html(html);
	}

	bindEvents() {
		const root = this.wrapper;
		root.on("click", "[data-action='go-notes']", () => frappe.set_route("notas-entrega"));
		root.on("click", "[data-action='go-reconciliation']", () => frappe.set_route("conciliacion-bancos"));
		root.on("click", "[data-action='go-bills']", () => frappe.set_route("gastos-cima"));
		root.on("click", "[data-action='refresh']", () => this.loadDashboard());
		root.on("click", "[data-action='new-advance']", () => this.openAdvanceDialog(""));

		root.on("click", ".cima-com-tab", (e) => {
			this.activeTab = $(e.currentTarget).attr("data-tab");
			root.find(".cima-com-tab").removeClass("active");
			$(e.currentTarget).addClass("active");
			root.find("#com-tab-por-pagar").toggle(this.activeTab === "por-pagar");
			root.find("#com-tab-futuras").toggle(this.activeTab === "futuras");
			root.find("#com-tab-historial").toggle(this.activeTab === "historial");
			root.find("#com-tab-equipo").toggle(this.activeTab === "equipo");
		});

		root.on("change", "#com-from, #com-to, #com-seller, #com-month, #com-include-prior", () => {
			this.filters.from_date = root.find("#com-from").val() || "";
			this.filters.to_date = root.find("#com-to").val() || "";
			this.filters.seller = root.find("#com-seller").val() || "";
			this.filters.month = root.find("#com-month").val() || "";
			this.filters.include_prior_unsettled = root.find("#com-include-prior").is(":checked") ? 1 : 0;
			this.loadDashboard();
		});

		root.on("click", "[data-preset]", (e) => {
			const p = $(e.currentTarget).attr("data-preset");
			const now = new Date();
			const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
			const day = now.getDay();
			const mon = new Date(now);
			mon.setDate(mon.getDate() + (day === 0 ? -6 : 1 - day));
			let fromD = new Date(mon);
			let toD = new Date(mon);
			toD.setDate(toD.getDate() + 6);
			if (p === "last-week") {
				fromD.setDate(fromD.getDate() - 7);
				toD.setDate(toD.getDate() - 7);
			} else if (p === "this-month") {
				fromD = new Date(now.getFullYear(), now.getMonth(), 1);
				toD = new Date(now.getFullYear(), now.getMonth() + 1, 0);
			}
			this.filters.from_date = iso(fromD);
			this.filters.to_date = iso(toD);
			root.find("#com-from").val(this.filters.from_date);
			root.find("#com-to").val(this.filters.to_date);
			this.loadDashboard();
		});

		root.on("click", "[data-pay-seller]", (e) => {
			const sellerUser = $(e.currentTarget).attr("data-pay-seller");
			const bucket = (this.data?.payable_by_seller || []).find((b) => b.seller_user === sellerUser);
			if (bucket) this.openPayoutDialog(bucket);
		});

		root.on("click", "[data-advance-seller]", (e) => {
			const sellerUser = $(e.currentTarget).attr("data-advance-seller");
			const ceiling = Number($(e.currentTarget).attr("data-advance-ceiling") || 0);
			this.openAdvanceDialog(sellerUser, ceiling);
		});

		root.on("click", "[data-cancel-payout]", (e) => {
			const name = $(e.currentTarget).attr("data-cancel-payout");
			this.openCancelPayoutDialog(name);
		});

		root.on("click", "[data-link-staff-customer]", (e) => {
			const staffUser = $(e.currentTarget).attr("data-link-staff-customer");
			const row = (this.data?.staff_receivables || []).find((r) => r.staff_user === staffUser);
			if (row) this.openLinkCustomerDialog(row);
		});
	}

	loadDashboard() {
		this.wrapper.find("#com-tab-por-pagar").html('<div class="cima-com-card text-center text-muted p-4">Cargando comisiones...</div>');
		frappe.call({
			method: "cima_ve.api.commissions.get_commissions_dashboard",
			args: this.filters,
			callback: (r) => {
				if (!r.message) return;
				this.data = r.message;
				this.renderSellerFilter();
				this.renderKpis();
				this.renderPayableTab();
				this.renderFutureTab();
				this.renderHistoryTab();
				this.renderStaffTab();
			},
		});
	}

	renderSellerFilter() {
		const sel = this.wrapper.find("#com-seller");
		const cur = this.filters.seller || "";
		const sellers = this.data?.config?.sellers || [];
		sel.html(
			`<option value="">Todos</option>` +
			sellers.map((s) => `<option value="${frappe.utils.escape_html(s.user)}">${frappe.utils.escape_html(s.fullname)}</option>`).join("")
		).val(cur);
	}

	renderKpis() {
		const k = this.data?.kpis || {};
		const bsRate = Number(k.bs_rate || 0);
		this.wrapper.find("#com-kpis").html(`
			<div class="cima-com-kpi" style="border-left-color:#16a34a;">
				<div class="cima-com-kpi-label">Comisiones por Pagar (Deuda)</div>
				<div class="cima-com-kpi-val" style="color:#15803d;">$${Number(k.payable_commission_usd || 0).toFixed(2)}</div>
				<div class="cima-com-kpi-sub">${k.payable_notes_count || 0} nota(s) 100% cobradas sin liquidar</div>
			</div>
			<div class="cima-com-kpi" style="border-left-color:#7c3aed;">
				<div class="cima-com-kpi-label">Deuda Equipo (Avances + Compras)</div>
				<div class="cima-com-kpi-val" style="color:#6d28d9;">$${Number(k.total_staff_debt_usd || k.open_advances_usd || 0).toFixed(2)}</div>
				<div class="cima-com-kpi-sub">Avances: $${Number(k.open_advances_usd || 0).toFixed(2)} · Compras al mayor: $${Number(k.total_internal_debt_usd || 0).toFixed(2)}</div>
			</div>
			<div class="cima-com-kpi" style="border-left-color:#d97706;">
				<div class="cima-com-kpi-label">Comisiones Futuras (Clientes deben)</div>
				<div class="cima-com-kpi-val" style="color:#b45309;">$${Number(k.future_commission_usd || 0).toFixed(2)}</div>
				<div class="cima-com-kpi-sub">${k.future_notes_count || 0} nota(s) Pendientes o Pago Parcial</div>
			</div>
			<div class="cima-com-kpi" style="border-left-color:#2563eb;">
				<div class="cima-com-kpi-label">Pagado en Mes (${frappe.utils.escape_html(k.month || "")})</div>
				<div class="cima-com-kpi-val" style="color:#1d4ed8;">$${Number(k.month_cash_paid_usd || 0).toFixed(2)}</div>
				<div class="cima-com-kpi-sub">Efectivamente transferido (liquidaciones + avances)</div>
			</div>
			<div class="cima-com-kpi">
				<div class="cima-com-kpi-label">Tasa BCV Oficial Hoy</div>
				<div class="cima-com-kpi-val">${bsRate > 0 ? `Bs. ${bsRate.toFixed(2)}` : "—"}</div>
				<div class="cima-com-kpi-sub">Base oficial para pagar comisiones en Bs</div>
			</div>
		`);
	}

	renderPayableTab() {
		const list = this.data?.payable_by_seller || [];
		const box = this.wrapper.find("#com-tab-por-pagar");
		if (!list.length) {
			box.html('<div class="cima-com-card text-center text-muted p-4">No hay comisiones pendientes por pagar en el corte seleccionado.</div>');
			return;
		}
		box.html(list.map((b) => {
			const advBadge = Number(b.open_advances_usd || 0) > 0
				? `<span class="cima-com-badge-adv">Avances: -$${Number(b.open_advances_usd).toFixed(2)}</span>`
				: "";
			const intBadge = Number(b.internal_debt_usd || 0) > 0
				? `<span class="cima-com-badge-warn">🛒 Compras internas (${b.internal_notes_count || 0}): -$${Number(b.internal_debt_usd).toFixed(2)}</span>`
				: "";
			const warnMissing = Number(b.missing_proof_count || 0) > 0
				? `<span class="cima-com-badge-warn">⚠️ ${b.missing_proof_count} nota(s) sin capture del cliente</span>`
				: `<span class="cima-com-badge-ok">✅ Todos los captures verificados</span>`;
			const rows = (b.notes || []).map((n) => {
				const proofBadge = n.has_client_proof
					? (n.client_proof_url ? `<a href="${frappe.utils.escape_html(n.client_proof_url)}" data-cima-capture-url="${frappe.utils.escape_html(n.client_proof_url)}" data-cima-title="Capture cliente — ${frappe.utils.escape_html(n.delivery_note)}">📎 Ver capture</a>` : `<span class="cima-com-badge-ok">Efectivo / OK</span>`)
					: `<span class="cima-com-badge-warn">⚠️ Sin capture</span>`;
				const priorTag = n.is_prior_unsettled ? ` <span class="label label-default" style="font-size:10px;">Semana ant.</span>` : "";
				const sharedTag = n.is_shared_sale
					? ` <span class="label" style="background:#ede9fe;color:#5b21b6;border:1px solid #ddd6fe;font-size:10px;" title="Venta compartida con ${frappe.utils.escape_html(n.partner_seller_name || "")}">🤝 ${Number(n.share_pct || 50)}% con ${frappe.utils.escape_html(n.partner_seller_name || "")}</span>`
					: "";
				const usdPart = Number(n.commission_usd_part || 0);
				const bcvPart = Number(n.commission_bs_usd_equiv || 0);
				const bcvBs = Number(n.commission_bs_bcv_amount || n.commission_bs_amount || 0);
				const divisaLine = usdPart > 0.009
					? `<div class="small" style="color:#16a34a;font-weight:700;">Divisa: $${usdPart.toFixed(2)}</div>`
					: "";
				const bcvLine = bcvPart > 0.009
					? `<div class="small" style="color:#2563eb;font-weight:700;">$${bcvPart.toFixed(2)} a BCV${bcvBs > 0 ? ` <span style="font-weight:400;">(${this.formatBs(bcvBs)})</span>` : ""}</div>`
					: "";
				return `
					<tr>
						<td><strong>${frappe.utils.escape_html(n.delivery_note)}</strong>${priorTag}${sharedTag}</td>
						<td>${frappe.utils.escape_html(n.customer_name)}</td>
						<td>${frappe.utils.escape_html(n.paid_date || n.posting_date)}<div class="small text-muted">Emisión: ${frappe.utils.escape_html(n.posting_date || "")}</div></td>
						<td>${frappe.utils.escape_html(n.commission_option || "")}<div class="small text-muted">${frappe.utils.escape_html(n.payment_method || "")}</div></td>
						<td class="text-right">$${Number(n.sale_amount_usd || 0).toFixed(2)}</td>
						<td class="text-right"><strong>$${Number(n.commission_usd_total || 0).toFixed(2)}</strong>${divisaLine}${bcvLine}</td>
						<td>${proofBadge}</td>
					</tr>
				`;
			}).join("");
			const bcvRate = Number(this.data?.kpis?.bcv_rate || this.data?.kpis?.bs_rate || 0);
			const bUsdPart = Number(b.commission_usd_part || 0);
			const bBcvPart = Number(b.commission_bs_usd_equiv || 0);
			const bBcvBs = Number(b.commission_bs_bcv_amount || b.commission_bs_amount || 0);
			return `
				<div class="cima-com-card" style="border-left:4px solid #16a34a;">
					<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px;">
						<div>
							<h4 style="margin:0;font-weight:700;">${frappe.utils.escape_html(b.seller_name)} <small class="text-muted">(${frappe.utils.escape_html(b.seller_user)})</small></h4>
							<div class="mt-1" style="display:flex;gap:6px;flex-wrap:wrap;align-items:center;">
								<span class="small text-muted">${b.notes_count} nota(s) cobradas · Ventas $${Number(b.sales_total_usd).toFixed(2)}</span>
								${warnMissing}
								${advBadge}
								${intBadge}
							</div>
						</div>
						<div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
							<div class="text-right">
								<div class="small text-muted">Bruto $${Number(b.gross_commission_usd).toFixed(2)} · Neto sugerido</div>
								<div style="font-size:18px;font-weight:800;color:#15803d;">$${Number(b.suggested_net_usd).toFixed(2)}</div>
								<div class="small" style="margin-top:2px;">
									<span style="color:#16a34a;font-weight:700;">En Divisa: $${bUsdPart.toFixed(2)}</span>
									·
									<span style="color:#2563eb;font-weight:700;">A Tasa BCV: $${bBcvPart.toFixed(2)}</span>${bBcvBs > 0 ? ` <span class="text-muted">(${this.formatBs(bBcvBs)}${bcvRate > 0 ? ` @ ${bcvRate.toFixed(2)}` : ""})</span>` : ""}
								</div>
							</div>
							<button type="button" class="btn btn-sm btn-success" data-pay-seller="${frappe.utils.escape_html(b.seller_user)}">💳 Pagar Liquidación</button>
							<button type="button" class="btn btn-sm btn-default" data-advance-seller="${frappe.utils.escape_html(b.seller_user)}">⚡ Avance</button>
						</div>
					</div>
					<div class="table-responsive">
						<table class="table table-bordered table-sm mb-0" style="font-size:12px;">
							<thead><tr><th>Nota</th><th>Cliente</th><th>Fecha Cobro Real</th><th>Modalidad</th><th class="text-right">Venta</th><th class="text-right">Comisión ($ / Bs)</th><th>Capture Cliente</th></tr></thead>
							<tbody>${rows}</tbody>
						</table>
					</div>
				</div>
			`;
		}).join(""));
	}

	renderFutureTab() {
		const list = this.data?.future_by_seller || [];
		const box = this.wrapper.find("#com-tab-futuras");
		if (!list.length) {
			box.html('<div class="cima-com-card text-center text-muted p-4">No hay comisiones futuras pendientes de cobro a clientes.</div>');
			return;
		}
		box.html(list.map((fb) => {
			const ceiling = Number(fb.partial_advance_ceiling_usd || 0);
			const rows = (fb.notes || []).map((n) => {
				const sharedTag = n.is_shared_sale
					? ` <span class="label" style="background:#ede9fe;color:#5b21b6;border:1px solid #ddd6fe;font-size:10px;">🤝 ${Number(n.share_pct || 50)}% con ${frappe.utils.escape_html(n.partner_seller_name || "")}</span>`
					: "";
				return `
				<tr>
					<td><strong>${frappe.utils.escape_html(n.delivery_note)}</strong>${sharedTag}</td>
					<td>${frappe.utils.escape_html(n.customer_name)}</td>
					<td>${frappe.utils.escape_html(n.posting_date || "")}</td>
					<td><span class="label ${n.estado === "Pago Parcial" ? "label-info" : "label-warning"}">${frappe.utils.escape_html(n.estado)}</span></td>
					<td class="text-right">$${Number(n.client_paid_usd || 0).toFixed(2)} / $${Number(n.total_to_pay_usd || 0).toFixed(2)}</td>
					<td class="text-right text-danger">$${Number(n.client_remaining_usd || 0).toFixed(2)}</td>
					<td class="text-right"><strong>$${Number(n.commission_usd_total || 0).toFixed(2)}</strong>${Number(n.proportional_partial_commission_usd || 0) > 0 ? `<div class="small text-primary">Prop. abonado: $${Number(n.proportional_partial_commission_usd).toFixed(2)}</div>` : ""}</td>
				</tr>
			`;
			}).join("");
			return `
				<div class="cima-com-card" style="border-left:4px solid #d97706;">
					<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px;">
						<div>
							<h4 style="margin:0;font-weight:700;">${frappe.utils.escape_html(fb.seller_name)}</h4>
							<div class="small text-muted">${fb.notes_count} nota(s) por cobrar (${fb.partial_notes_count} en Pago Parcial · Abonado por clientes: $${Number(fb.client_paid_partial_usd).toFixed(2)})</div>
						</div>
						<div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;">
							<div class="text-right">
								<div class="small text-muted">Comisión futura total: <strong>$${Number(fb.future_commission_usd).toFixed(2)}</strong></div>
								<div class="small" style="color:#6d28d9;">Tope sugerido para avance (abonos): <strong>$${ceiling.toFixed(2)}</strong>${Number(fb.open_advances_usd || 0) > 0 ? ` · Avance ya otorgado: $${Number(fb.open_advances_usd).toFixed(2)}` : ""}</div>
							</div>
							<button type="button" class="btn btn-sm btn-warning" data-advance-seller="${frappe.utils.escape_html(fb.seller_user)}" data-advance-ceiling="${ceiling.toFixed(2)}">⚡ Dar Avance</button>
						</div>
					</div>
					<div class="table-responsive">
						<table class="table table-bordered table-sm mb-0" style="font-size:12px;">
							<thead><tr><th>Nota</th><th>Cliente</th><th>Fecha</th><th>Estado</th><th class="text-right">Cobrado / Total</th><th class="text-right">Cliente Debe</th><th class="text-right">Comisión Futura</th></tr></thead>
							<tbody>${rows}</tbody>
						</table>
					</div>
				</div>
			`;
		}).join(""));
	}

	renderHistoryTab() {
		const monthly = this.data?.monthly_by_seller || [];
		const payouts = this.data?.payouts || [];
		const monthLabel = this.data?.kpis?.month || "";
		const box = this.wrapper.find("#com-tab-historial");

		const monthlyRows = monthly.length
			? monthly.map((m) => `
				<tr>
					<td><strong>${frappe.utils.escape_html(m.seller_name)}</strong><div class="small text-muted">${frappe.utils.escape_html(m.seller_user)}</div></td>
					<td class="text-center">${m.settlements_count} liq. / ${m.advances_count} av.</td>
					<td class="text-right">$${Number(m.gross_liquidated_usd || 0).toFixed(2)}</td>
					<td class="text-right">$${Number(m.advances_given_usd || 0).toFixed(2)}</td>
					<td class="text-right">-$${Number(m.advances_deducted_usd || 0).toFixed(2)}</td>
					<td class="text-right" style="font-weight:800;color:#1d4ed8;">$${Number(m.total_cash_paid_usd || 0).toFixed(2)}</td>
					<td class="text-right">${Number(m.total_bs_paid || 0) > 0 ? this.formatBs(m.total_bs_paid) : "—"}</td>
				</tr>`).join("")
			: `<tr><td colspan="7" class="text-center text-muted p-3">Sin pagos registrados en ${frappe.utils.escape_html(monthLabel)}.</td></tr>`;

		const payoutRows = payouts.length
			? payouts.map((p) => {
				const isCancelled = p.status === "Anulada";
				const catLabel = p.advance_category ? ` · ${frappe.utils.escape_html(p.advance_category)}` : "";
				const typeBadge = p.payout_type === "Avance"
					? `<span class="cima-com-badge-adv">Avance${catLabel}${Number(p.advance_remaining_usd || 0) > 0 && !isCancelled ? ` (Resta $${Number(p.advance_remaining_usd).toFixed(2)})` : ""}</span>`
					: `<span class="cima-com-badge-ok">Liquidación (${p.items_count || 0} notas)</span>`;
				const proofLink = p.proof_url ? `<a href="${frappe.utils.escape_html(p.proof_url)}" data-cima-capture-url="${frappe.utils.escape_html(p.proof_url)}" data-cima-title="Capture comisión — ${frappe.utils.escape_html(p.name)}">📎 Capture</a>` : `<span class="text-muted">Sin capture</span>`;
				const pdfHref = `/api/method/cima_ve.api.commissions.download_commission_payout_pdf?payout_name=${encodeURIComponent(p.name)}`;
				const pdfLink = `<a href="${pdfHref}" data-cima-pdf-url="${pdfHref}" data-cima-title="Comprobante ${frappe.utils.escape_html(p.name)}" data-cima-filename="Comision_${frappe.utils.escape_html(p.name)}.pdf">📄 PDF</a>`;
				const links = [
					p.cima_bill ? `<a href="/app/cima-bill/${encodeURIComponent(p.cima_bill)}" target="_blank">${frappe.utils.escape_html(p.cima_bill)}</a>` : "",
					p.journal_entry ? `<a href="/app/journal-entry/${encodeURIComponent(p.journal_entry)}" target="_blank">${frappe.utils.escape_html(p.journal_entry)}</a>` : "",
				].filter(Boolean).join("<br>");
				const cancelBtn = !isCancelled ? `<button type="button" class="btn btn-xs btn-danger" data-cancel-payout="${frappe.utils.escape_html(p.name)}">Anular</button>` : `<span class="label label-danger">Anulada</span>`;
				const intDed = Number(p.internal_purchases_deducted_usd || 0);
				const advDed = Number(p.advances_deducted_usd || 0);
				const dedSummary = [
					advDed > 0 ? `Av: -$${advDed.toFixed(2)}` : "",
					intDed > 0 ? `Comp: -$${intDed.toFixed(2)}` : "",
				].filter(Boolean).join("<br>") || "—";
				return `
					<tr style="${isCancelled ? "opacity:0.55;" : ""}">
						<td><strong>${frappe.utils.escape_html(p.name)}</strong><div class="small text-muted">${frappe.utils.escape_html(p.payout_date || "")}</div></td>
						<td>${frappe.utils.escape_html(p.seller_name)}</td>
						<td>${typeBadge}</td>
						<td class="text-right">$${Number(p.gross_commission_usd || 0).toFixed(2)}</td>
						<td class="text-right small">${dedSummary}</td>
						<td class="text-right"><strong>$${Number(p.net_paid_usd || 0).toFixed(2)}</strong>${Number(p.paid_bs_amount || 0) > 0 ? `<div class="small text-muted">${this.formatBs(p.paid_bs_amount)}</div>` : ""}</td>
						<td class="small">${frappe.utils.escape_html(p.payment_method || "")}${p.reference ? `<br>Ref: ${frappe.utils.escape_html(p.reference)}` : ""}<br>${proofLink} · ${pdfLink}</td>
						<td class="small">${links || "—"}</td>
						<td>${cancelBtn}</td>
					</tr>`;
			}).join("")
			: `<tr><td colspan="9" class="text-center text-muted p-3">Todavía no se han registrado liquidaciones ni avances de comisión.</td></tr>`;

		box.html(`
			<div class="cima-com-card">
				<h4 style="margin-top:0;font-weight:700;">Resumen Mensual por Vendedor (${frappe.utils.escape_html(monthLabel)})</h4>
				<div class="table-responsive">
					<table class="table table-bordered table-sm mb-0" style="font-size:12px;">
						<thead><tr><th>Vendedor</th><th class="text-center">Movimientos</th><th class="text-right">Bruto Liquidado</th><th class="text-right">Avances Dados</th><th class="text-right">Avances Desc.</th><th class="text-right">Total Pagado Mes ($)</th><th class="text-right">Total Bs</th></tr></thead>
						<tbody>${monthlyRows}</tbody>
					</table>
				</div>
			</div>
			<div class="cima-com-card">
				<h4 style="margin-top:0;font-weight:700;">Historial de Liquidaciones y Avances</h4>
				<div class="table-responsive">
					<table class="table table-bordered table-sm mb-0" style="font-size:12px;">
						<thead><tr><th>Documento / Fecha</th><th>Vendedor</th><th>Tipo</th><th class="text-right">Bruto</th><th class="text-right">Descuentos</th><th class="text-right">Neto Pagado</th><th>Pago / Capture / PDF</th><th>Gasto / Asiento</th><th>Acción</th></tr></thead>
						<tbody>${payoutRows}</tbody>
					</table>
				</div>
			</div>
		`);
	}

	renderStaffTab() {
		const rows = this.data?.staff_receivables || [];
		const box = this.wrapper.find("#com-tab-equipo");
		if (!rows.length) {
			box.html('<div class="cima-com-card text-center text-muted p-4">No hay usuarios activos del equipo configurados.</div>');
			return;
		}
		const trHtml = rows.map((r) => {
			const cats = Object.entries(r.advances_by_category || {})
				.map(([k, v]) => `<span class="cima-com-badge-adv" style="margin:1px;">${frappe.utils.escape_html(k)}: $${Number(v).toFixed(2)}</span>`)
				.join(" ");
			const intNotesHtml = (r.internal_notes || []).length
				? (r.internal_notes || []).map((n) => `<div class="small text-muted">${frappe.utils.escape_html(n.delivery_note)} (${frappe.utils.escape_html(n.posting_date)}): <strong>$${Number(n.remaining_amount).toFixed(2)}</strong></div>`).join("")
				: `<span class="small text-muted">Sin notas pendientes</span>`;
			const custHtml = r.linked_customer
				? `<strong>${frappe.utils.escape_html(r.linked_customer_name || r.linked_customer)}</strong>`
				: `<span class="text-muted small">Sin vincular</span>`;
			const netPos = Number(r.net_position_usd || 0);
			const netHtml = netPos > 0.009
				? `<span style="color:#15803d;font-weight:800;">+$${netPos.toFixed(2)}</span><div class="small text-muted">A favor del equipo</div>`
				: netPos < -0.009
				? `<span style="color:#dc2626;font-weight:800;">-$${Math.abs(netPos).toFixed(2)}</span><div class="small text-danger">Debe a CIMA</div>`
				: `<span class="text-muted">$0.00</span>`;
			return `
				<tr>
					<td>
						<strong>${frappe.utils.escape_html(r.staff_name)}</strong>
						<div class="small text-muted">${frappe.utils.escape_html(r.staff_user)}</div>
					</td>
					<td>
						<div>${custHtml}</div>
						<button type="button" class="btn btn-xs btn-default mt-1" data-link-staff-customer="${frappe.utils.escape_html(r.staff_user)}">🔗 ${r.linked_customer ? "Cambiar" : "Vincular Cliente"}</button>
					</td>
					<td>
						<strong>$${Number(r.open_advances_usd || 0).toFixed(2)}</strong>
						<div class="mt-1">${cats || `<span class="small text-muted">Sin avances</span>`}</div>
					</td>
					<td>
						<strong>$${Number(r.internal_debt_usd || 0).toFixed(2)}</strong>
						${intNotesHtml}
					</td>
					<td class="text-right"><strong style="color:${Number(r.total_debt_usd || 0) > 0 ? "#b91c1c" : "#475569"};">$${Number(r.total_debt_usd || 0).toFixed(2)}</strong></td>
					<td class="text-right">$${Number(r.available_commission_usd || 0).toFixed(2)}</td>
					<td class="text-right">${netHtml}</td>
					<td>
						<button type="button" class="btn btn-xs btn-warning" data-advance-seller="${frappe.utils.escape_html(r.staff_user)}">⚡ + Avance</button>
					</td>
				</tr>
			`;
		}).join("");

		box.html(`
			<div class="cima-com-card">
				<div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:12px;">
					<div>
						<h4 style="margin:0;font-weight:700;">Cuenta por Cobrar del Equipo (Almuerzos, Pasajes y Compras al Mayor)</h4>
						<div class="small text-muted">Vincula a cada persona con su Cliente interno para cruzar automáticamente sus compras al mayor al pagar comisiones semanales.</div>
					</div>
					<button type="button" class="btn btn-sm btn-warning" data-action="new-advance">⚡ Registrar Avance (Almuerzo / Pasaje)</button>
				</div>
				<div class="table-responsive">
					<table class="table table-bordered table-hover table-sm mb-0" style="font-size:12px;">
						<thead>
							<tr>
								<th>Miembro del Equipo</th>
								<th>Cliente Interno (Mayor)</th>
								<th>Avances en Efectivo</th>
								<th>Compras Internas Pendientes</th>
								<th class="text-right">Total Debe</th>
								<th class="text-right">Comisión Disp.</th>
								<th class="text-right">Balance Neto</th>
								<th>Acción</th>
							</tr>
						</thead>
						<tbody>${trHtml}</tbody>
					</table>
				</div>
			</div>
		`);
	}

	openLinkCustomerDialog(staffRow) {
		const customers = this.data?.config?.customers || [];
		const custOptions = [""].concat(customers.map((c) => c.name));
		const d = new frappe.ui.Dialog({
			title: `Vincular Cliente Interno — ${staffRow.staff_name}`,
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "desc",
					options: `<p class="small text-muted">Selecciona el Cliente de ERPNext con el que se facturan las compras al mayor de <strong>${frappe.utils.escape_html(staffRow.staff_name)}</strong>. Sus Notas de Entrega pendientes aparecerán listas para cruzar al liquidar comisiones.</p>`,
				},
				{
					label: "Cliente Interno en ERPNext",
					fieldname: "linked_customer",
					fieldtype: "Select",
					options: custOptions.join("\n"),
					default: staffRow.linked_customer || "",
				},
				{
					label: "Notas (Opcional)",
					fieldname: "notes",
					fieldtype: "Small Text",
				},
			],
			primary_action_label: "Guardar Vínculo",
			primary_action: (values) => {
				frappe.call({
					method: "cima_ve.api.commissions.save_staff_customer_link",
					args: {
						staff_user: staffRow.staff_user,
						linked_customer: values.linked_customer || "",
						notes: values.notes || "",
					},
					freeze: true,
					callback: (r) => {
						if (r.message?.ok) {
							d.hide();
							frappe.show_alert({
								message: values.linked_customer
									? `${staffRow.staff_name} vinculado con cliente ${values.linked_customer}.`
									: `Vínculo de cliente removido para ${staffRow.staff_name}.`,
								indicator: "green",
							});
							this.loadDashboard();
						}
					},
				});
			},
		});
		d.show();
	}

	openPayoutDialog(bucket) {
		const methods = this.data?.config?.payment_methods || ["Efectivo USD", "Pago Móvil / Bs", "Zelle", "Binance Pay"];
		const openAdv = Number(bucket.open_advances_usd || 0);
		const notes = bucket.notes || [];
		const internalNotes = bucket.internal_notes || [];
		const rowsHtml = notes.map((n) => `
			<tr>
				<td class="text-center"><input type="checkbox" data-pay-dn="${frappe.utils.escape_html(n.delivery_note)}" data-pay-comm="${Number(n.commission_usd_total || 0)}" data-pay-usd="${Number(n.commission_usd_part || 0)}" data-pay-bcv="${Number(n.commission_bs_usd_equiv || 0)}" checked /></td>
				<td><strong>${frappe.utils.escape_html(n.delivery_note)}</strong></td>
				<td>${frappe.utils.escape_html(n.customer_name)}</td>
				<td>${frappe.utils.escape_html(n.paid_date || "")}</td>
				<td class="text-right">
					<strong>$${Number(n.commission_usd_total || 0).toFixed(2)}</strong>
					${Number(n.commission_usd_part || 0) > 0.009 ? `<div class="small text-success">Divisa: $${Number(n.commission_usd_part).toFixed(2)}</div>` : ""}
					${Number(n.commission_bs_usd_equiv || 0) > 0.009 ? `<div class="small text-primary">$${Number(n.commission_bs_usd_equiv).toFixed(2)} a BCV</div>` : ""}
				</td>
				<td>${n.has_client_proof ? "✅ OK" : "⚠️ Sin capture"}</td>
			</tr>
		`).join("");

		const internalPickerHtml = internalNotes.length
			? `
				<div class="mt-3 mb-2" style="background:#fffbeb;border:1px solid #fcd34d;border-radius:8px;padding:10px;">
					<div style="font-weight:700;color:#92400e;font-size:12.5px;margin-bottom:6px;">🛒 Compras Internas al Mayor Pendientes (${frappe.utils.escape_html(bucket.linked_customer_name || bucket.linked_customer || "")})</div>
					<div class="small text-muted mb-2">Marca las notas internas que deseas cruzar contra esta comisión (se marcarán pagadas por <strong>Cruce con Comisiones</strong> sin generar ingreso falso en bancos).</div>
					<div class="table-responsive" style="max-height:160px;overflow:auto;">
						<table class="table table-bordered table-sm mb-0" style="font-size:12px;background:#fff;">
							<thead><tr><th style="width:32px;"></th><th>Nota Interna</th><th>Fecha</th><th>Estado</th><th class="text-right">Pendiente ($)</th></tr></thead>
							<tbody>
								${internalNotes.map((inote) => `
									<tr>
										<td class="text-center"><input type="checkbox" data-int-dn="${frappe.utils.escape_html(inote.delivery_note)}" data-int-rem="${Number(inote.remaining_amount || 0)}" checked /></td>
										<td><strong>${frappe.utils.escape_html(inote.delivery_note)}</strong></td>
										<td>${frappe.utils.escape_html(inote.posting_date || "")}</td>
										<td>${frappe.utils.escape_html(inote.estado || "")}</td>
										<td class="text-right text-danger"><strong>$${Number(inote.remaining_amount || 0).toFixed(2)}</strong></td>
									</tr>
								`).join("")}
							</tbody>
						</table>
					</div>
				</div>
			`
			: "";

		const d = new frappe.ui.Dialog({
			title: `Pagar Liquidación Semanal — ${bucket.seller_name}`,
			size: "large",
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "notes_picker",
					options: `
						<p class="small text-muted mb-2">Marca las notas 100% cobradas que vas a liquidar hoy. Quedarán bloqueadas para evitar pagos duplicados.</p>
						<div class="table-responsive" style="max-height:200px;overflow:auto;">
							<table class="table table-bordered table-sm mb-0" style="font-size:12px;">
								<thead><tr><th style="width:32px;"></th><th>Nota</th><th>Cliente</th><th>Cobro</th><th class="text-right">Comisión</th><th>Capture</th></tr></thead>
								<tbody>${rowsHtml}</tbody>
							</table>
						</div>
						${internalPickerHtml}
					`,
				},
				{
					label: `Descontar de avances en efectivo (Disponible: $${openAdv.toFixed(2)})`,
					fieldname: "advance_deduction",
					fieldtype: "Float",
					default: Math.min(openAdv, Number(bucket.gross_commission_usd || 0)),
					hidden: openAdv <= 0 ? 1 : 0,
				},
				{ label: "Fecha de Pago", fieldname: "payout_date", fieldtype: "Date", default: frappe.datetime.get_today(), reqd: 1 },
				{ label: "Método de Pago al Vendedor", fieldname: "payment_method", fieldtype: "Select", options: methods.join("\n"), default: methods[0], reqd: 1 },
				{ label: "Referencia de Transferencia", fieldname: "reference", fieldtype: "Data" },
				{
					fieldtype: "HTML",
					fieldname: "proof_box",
					options: `
						<div class="form-group">
							<label class="control-label small" id="com-payout-proof-label">Capture del pago al vendedor</label>
							<input type="file" id="com-payout-proof-file" class="form-control input-sm" accept="image/*,.pdf" />
							<div id="com-payout-proof-preview" class="small text-muted mt-1"></div>
						</div>
					`,
				},
				{ label: "Crear borrador de Asiento Contable (Journal Entry) en ERPNext", fieldname: "create_journal_entry", fieldtype: "Check", default: 1 },
				{ label: "Notas internas", fieldname: "notes", fieldtype: "Small Text" },
				{ fieldtype: "HTML", fieldname: "live_summary", options: "" },
			],
			primary_action_label: "Confirmar Pago de Comisión",
			primary_action: async (values) => {
				const selected = d.$wrapper.find("[data-pay-dn]:checked").toArray().map((el) => $(el).attr("data-pay-dn")).filter(Boolean);
				if (!selected.length) return frappe.msgprint("Selecciona al menos una Nota de Entrega.");
				const selectedInternal = d.$wrapper.find("[data-int-dn]:checked").toArray().map((el) => $(el).attr("data-int-dn")).filter(Boolean);
				const gross = d.$wrapper.find("[data-pay-dn]:checked").toArray().reduce((acc, el) => acc + Number($(el).attr("data-pay-comm") || 0), 0);
				const ded = openAdv > 0 ? Math.min(Math.max(Number(values.advance_deduction || 0), 0), openAdv, gross) : 0;
				const intSelectedTotal = d.$wrapper.find("[data-int-dn]:checked").toArray().reduce((acc, el) => acc + Number($(el).attr("data-int-rem") || 0), 0);
				const intApplied = Math.min(intSelectedTotal, Math.max(gross - ded, 0));
				const net = Math.max(gross - ded - intApplied, 0);
				const isCash = this.isCashMethod(values.payment_method);
				const fileEl = d.$wrapper.find("#com-payout-proof-file")[0];
				const file = fileEl && fileEl.files && fileEl.files[0];
				if (net > 0.009 && !isCash && !file) {
					return frappe.msgprint("Debes adjuntar el capture del pago al vendedor para este método de pago.");
				}
				let fileB64 = "";
				if (file) {
					if (file.size > 5 * 1024 * 1024) return frappe.msgprint("El comprobante supera el tamaño máximo de 5 MB.");
					fileB64 = await new Promise((resolve, reject) => {
						const r = new FileReader();
						r.onload = () => resolve(String(r.result || ""));
						r.onerror = () => reject(new Error("read_error"));
						r.readAsDataURL(file);
					});
				}
				frappe.call({
					method: "cima_ve.api.commissions.create_commission_payout",
					args: {
						seller_user: bucket.seller_user,
						delivery_notes: JSON.stringify(selected),
						internal_delivery_notes: JSON.stringify(selectedInternal),
						payout_date: values.payout_date,
						payment_method: values.payment_method,
						period_from: this.filters.from_date,
						period_to: this.filters.to_date,
						advance_deduction: openAdv > 0 ? ded : 0,
						reference: values.reference || "",
						file_name: file ? file.name : "",
						file_data_base64: fileB64,
						notes: values.notes || "",
						create_journal_entry: values.create_journal_entry ? 1 : 0,
					},
					freeze: true,
					freeze_message: "Registrando liquidación, cruces internos y borrador contable...",
					callback: (r) => {
						if (r.message?.ok) {
							d.hide();
							const intMsg = Number(r.message.internal_purchases_deducted_usd || 0) > 0
								? ` · Compras internas cruzadas: -$${Number(r.message.internal_purchases_deducted_usd).toFixed(2)}`
								: "";
							frappe.show_alert({
								message: `Liquidación ${r.message.payout} registrada ($${Number(r.message.net_paid_usd).toFixed(2)} neto${intMsg}).`,
								indicator: "green",
							});
							this.loadDashboard();
						}
					},
				});
			},
		});

		const refreshSummary = () => {
			const checkedBoxes = d.$wrapper.find("[data-pay-dn]:checked").toArray();
			const gross = checkedBoxes.reduce((acc, el) => acc + Number($(el).attr("data-pay-comm") || 0), 0);
			const selUsd = checkedBoxes.reduce((acc, el) => acc + Number($(el).attr("data-pay-usd") || 0), 0);
			const selBcv = checkedBoxes.reduce((acc, el) => acc + Number($(el).attr("data-pay-bcv") || 0), 0);
			const bcvRate = Number(this.data?.kpis?.bcv_rate || this.data?.kpis?.bs_rate || 0);
			const ded = openAdv > 0 ? Math.min(Math.max(Number(d.get_value("advance_deduction") || 0), 0), openAdv, gross) : 0;
			const intSelectedTotal = d.$wrapper.find("[data-int-dn]:checked").toArray().reduce((acc, el) => acc + Number($(el).attr("data-int-rem") || 0), 0);
			const intApplied = Math.min(intSelectedTotal, Math.max(gross - ded, 0));
			const net = Math.max(gross - ded - intApplied, 0);
			const bcvBsToday = bcvRate > 0 ? selBcv * bcvRate : 0;
			const cash = this.isCashMethod(d.get_value("payment_method"));
			d.$wrapper.find("#com-payout-proof-label").html(
				net > 0.009 && !cash
					? `Capture del pago al vendedor <span style="color:#dc2626;font-weight:700;">* (Obligatorio)</span>`
					: `Capture del pago al vendedor <span class="text-muted">(Opcional${net <= 0.009 ? " — cruce total sin transferencia" : ""})</span>`
			);
			d.fields_dict.live_summary.$wrapper.html(`
				<div style="background:#ecfdf5;border:1px solid #10b981;border-radius:8px;padding:10px;">
					<div>
						Comisión bruta: <strong>$${gross.toFixed(2)}</strong>
						(<span style="color:#15803d;font-weight:700;">En Divisa: $${selUsd.toFixed(2)}</span> · <span style="color:#1d4ed8;font-weight:700;">A Tasa BCV: $${selBcv.toFixed(2)}</span>${bcvBsToday > 0 ? ` = ${this.formatBs(bcvBsToday)}` : ""})
						${ded > 0 ? ` · Avances: <strong>-$${ded.toFixed(2)}</strong>` : ""}
						${intApplied > 0 ? ` · Compras internas: <strong>-$${intApplied.toFixed(2)}</strong>` : ""}
					</div>
					<div style="font-size:16px;font-weight:800;color:#065f46;margin-top:4px;">Neto a transferir al vendedor hoy: $${net.toFixed(2)}</div>
					${intSelectedTotal > intApplied + 0.01 ? `<div class="small text-warning mt-1">Nota: Quedarán $${(intSelectedTotal - intApplied).toFixed(2)} de compras internas pendientes para la próxima semana.</div>` : ""}
				</div>
			`);
		};

		d.show();
		d.$wrapper.on("change", "[data-pay-dn], [data-int-dn]", refreshSummary);
		d.fields_dict.payment_method.$input.on("change", refreshSummary);
		if (d.fields_dict.advance_deduction) d.fields_dict.advance_deduction.$input.on("input change", refreshSummary);
		d.$wrapper.on("change", "#com-payout-proof-file", (e) => {
			const f = e.target.files && e.target.files[0];
			d.$wrapper.find("#com-payout-proof-preview").text(f ? `Archivo: ${f.name}` : "");
		});
		refreshSummary();
	}

	openAdvanceDialog(preselectedSeller = "", suggestedCeiling = 0) {
		const staff = this.data?.config?.staff_members?.length ? this.data.config.staff_members : (this.data?.config?.sellers || []);
		const methods = this.data?.config?.payment_methods || ["Efectivo USD", "Pago Móvil / Bs", "Zelle", "Binance Pay"];
		const categories = this.data?.config?.advance_categories || [
			"Almuerzo",
			"Pasaje / Transporte",
			"Adelanto de Comisión",
			"Préstamo Personal",
			"Otro",
		];
		const sellerOptions = staff.map((s) => s.user).join("\n");
		const defaultCat = suggestedCeiling > 0 ? "Adelanto de Comisión" : "Almuerzo";
		const d = new frappe.ui.Dialog({
			title: "Registrar Avance Equipo (Almuerzo, Pasaje, Adelanto)",
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "hint",
					options: `<div class="alert alert-info small mb-2">Este avance quedará registrado en la <strong>Cuenta por Cobrar del Equipo</strong> y se descontará automáticamente por FIFO en la próxima liquidación de comisiones.${suggestedCeiling > 0 ? `<br><strong>Tope proporcional sugerido sobre abonos parciales: $${suggestedCeiling.toFixed(2)}</strong>` : ""}</div>`,
				},
				{ label: "Miembro del Equipo / Vendedor", fieldname: "seller_user", fieldtype: "Select", options: sellerOptions, default: preselectedSeller || (staff[0]?.user || ""), reqd: 1 },
				{ label: "Concepto / Motivo", fieldname: "advance_category", fieldtype: "Select", options: categories.join("\n"), default: defaultCat, reqd: 1 },
				{ label: "Monto del Avance (USD)", fieldname: "amount_usd", fieldtype: "Float", default: suggestedCeiling > 0 ? suggestedCeiling : 0, reqd: 1 },
				{ label: "Fecha del Avance", fieldname: "payout_date", fieldtype: "Date", default: frappe.datetime.get_today(), reqd: 1 },
				{ label: "Método de Pago", fieldname: "payment_method", fieldtype: "Select", options: methods.join("\n"), default: methods[0], reqd: 1 },
				{ label: "Referencia", fieldname: "reference", fieldtype: "Data" },
				{
					fieldtype: "HTML",
					fieldname: "adv_proof_box",
					options: `
						<div class="form-group">
							<label class="control-label small" id="com-adv-proof-label">Capture del avance</label>
							<input type="file" id="com-adv-proof-file" class="form-control input-sm" accept="image/*,.pdf" />
						</div>
					`,
				},
				{ label: "Crear borrador de Asiento Contable (Journal Entry)", fieldname: "create_journal_entry", fieldtype: "Check", default: 1 },
				{ label: "Detalle / Nota", fieldname: "notes", fieldtype: "Small Text", default: `Avance: ${defaultCat}` },
			],
			primary_action_label: "Registrar Avance",
			primary_action: async (values) => {
				const amt = Number(values.amount_usd || 0);
				if (amt <= 0) return frappe.msgprint("Ingresa un monto mayor a 0.");
				const isCash = this.isCashMethod(values.payment_method);
				const fileEl = d.$wrapper.find("#com-adv-proof-file")[0];
				const file = fileEl && fileEl.files && fileEl.files[0];
				if (!isCash && !file) return frappe.msgprint("Debes adjuntar el capture del avance para métodos electrónicos.");
				let fileB64 = "";
				if (file) {
					if (file.size > 5 * 1024 * 1024) return frappe.msgprint("El comprobante supera 5 MB.");
					fileB64 = await new Promise((resolve, reject) => {
						const r = new FileReader();
						r.onload = () => resolve(String(r.result || ""));
						r.onerror = () => reject(new Error("read_error"));
						r.readAsDataURL(file);
					});
				}
				frappe.call({
					method: "cima_ve.api.commissions.create_commission_advance",
					args: {
						seller_user: values.seller_user,
						advance_category: values.advance_category || "Otro",
						amount_usd: amt,
						payout_date: values.payout_date,
						payment_method: values.payment_method,
						reference: values.reference || "",
						file_name: file ? file.name : "",
						file_data_base64: fileB64,
						notes: values.notes || "",
						create_journal_entry: values.create_journal_entry ? 1 : 0,
					},
					freeze: true,
					freeze_message: "Registrando avance del equipo...",
					callback: (r) => {
						if (r.message?.ok) {
							d.hide();
							frappe.show_alert({
								message: `Avance (${values.advance_category}) ${r.message.payout} registrado por $${amt.toFixed(2)}.`,
								indicator: "green",
							});
							this.loadDashboard();
						}
					},
				});
			},
		});
		const syncLabel = () => {
			const cash = this.isCashMethod(d.get_value("payment_method"));
			d.$wrapper.find("#com-adv-proof-label").html(
				cash ? `Capture del avance <span class="text-muted">(Opcional para efectivo)</span>` : `Capture del avance <span style="color:#dc2626;font-weight:700;">* (Obligatorio)</span>`
			);
		};
		d.show();
		d.fields_dict.payment_method.$input.on("change", syncLabel);
		d.fields_dict.advance_category.$input.on("change", () => {
			const cat = d.get_value("advance_category") || "";
			const curNote = String(d.get_value("notes") || "").trim();
			if (!curNote || curNote.startsWith("Avance:")) {
				d.set_value("notes", `Avance: ${cat}`);
			}
		});
		syncLabel();
	}

	openCancelPayoutDialog(payoutName) {
		const d = new frappe.ui.Dialog({
			title: `Anular ${payoutName}`,
			fields: [
				{ fieldtype: "HTML", fieldname: "warn", options: `<p>Al anular <strong>${frappe.utils.escape_html(payoutName)}</strong>, las notas volverán a quedar disponibles en <strong>Por Pagar</strong>, se restaurará cualquier avance descontado y se anulará el gasto / borrador de asiento vinculado.</p>` },
				{ label: "Motivo", fieldname: "reason", fieldtype: "Small Text" },
			],
			primary_action_label: "Confirmar Anulación",
			primary_action: (values) => {
				frappe.call({
					method: "cima_ve.api.commissions.cancel_commission_payout",
					args: { payout_name: payoutName, reason: values.reason || "" },
					freeze: true,
					callback: (r) => {
						if (r.message?.ok) {
							d.hide();
							frappe.show_alert({ message: `${payoutName} anulado.`, indicator: "orange" });
							this.loadDashboard();
						}
					},
				});
			},
		});
		d.show();
	}
}
