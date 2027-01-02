frappe.pages["notas-entrega"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: "Notas de Entrega",
		single_column: true,
	});
	new CimaNotasEntrega(page, wrapper);
};

class CimaNotasEntrega {
	constructor(page, wrapper) {
		this.page = page;
		this.wrapper = $(wrapper);
		this.data = null;
		this.notesRequest = 0;
		this.filters = {
			status: "",
			from_date: "",
			to_date: "",
			seller: "",
			search: "",
		};
		this.renderShell();
		this.bindEvents();
		this.loadNotes();
	}

	renderShell() {
		const html = `
			<div class="cima-ne-shell">
				<div class="cima-ne-hero">
					<div class="cima-hero-brand">
						<img src="/assets/cima_ve/images/cima-logo-blanco.png" alt="CIMA" class="cima-hero-logo" onerror="this.style.display='none'" />
						<div>
							<h2 id="ne-hero-title">Control de Notas de Entrega — Cima Electronic</h2>
							<p id="ne-hero-subtitle">Seguimiento de despachos pendientes de pago: registra pagos (con método e impuestos) o revierte una nota (solo admin).</p>
						</div>
					</div>
					<div class="d-flex" style="gap:8px;flex-wrap:wrap;align-items:center;">
						<button type="button" class="cima-btn-primary" data-action="go-pos">+ Nueva Nota de Entrega</button>
						<button type="button" class="cima-btn-ghost" data-action="go-reconciliation" id="ne-btn-reconciliation" style="display:none;">🏦 Conciliación Bancaria</button>
						<button type="button" class="cima-btn-ghost" data-action="go-commissions" id="ne-btn-commissions" style="display:none;">💰 Comisiones Semanales</button>
						<button type="button" class="cima-btn-ghost" data-action="calc-commission" id="ne-btn-calc-commission" style="display:none;">Calcular Comisiones</button>
						<button type="button" class="cima-btn-ghost" data-action="go-clients" id="ne-btn-clients" style="display:none;">Clientes y Consumo</button>
						<button type="button" class="cima-btn-ghost" data-action="refresh">Actualizar</button>
					</div>
				</div>

				<div class="cima-ne-card">
					<div class="cima-ne-filters">
						<div>
							<label class="small text-muted">Estado</label>
							<select id="ne-filter-status" class="form-control input-sm">
								<option value="">Todos</option>
								<option value="Pendiente" selected>Pendiente por Cobrar</option>
								<option value="Pago Parcial">Pago Parcial</option>
								<option value="Pagada">Pagada</option>
								<option value="Cancelada">Cancelada</option>
							</select>
						</div>
						<div id="ne-seller-filter-wrap">
							<label class="small text-muted">Vendedor</label>
							<select id="ne-filter-seller" class="form-control input-sm">
								<option value="">Todos</option>
							</select>
						</div>
						<div>
							<label class="small text-muted">Desde</label>
							<input type="date" id="ne-filter-from" class="form-control input-sm" />
						</div>
						<div>
							<label class="small text-muted">Hasta</label>
							<input type="date" id="ne-filter-to" class="form-control input-sm" />
						</div>
						<div>
							<label class="small text-muted">Buscar (N° o Cliente)</label>
							<input type="text" id="ne-filter-search" class="form-control input-sm" placeholder="MAT-DN o cliente..." />
						</div>
					</div>
				</div>

				<div class="cima-ne-kpis" id="ne-kpis"></div>

				<div id="ne-clients-container">
					<div class="cima-ne-card text-center text-muted p-4">Cargando notas de entrega...</div>
				</div>
			</div>
		`;
		this.wrapper.find(".layout-main-section").html(html);
		this.filters.status = "Pendiente";
	}

	bindEvents() {
		const root = this.wrapper;
		root.on("click", "[data-action='go-pos']", () => frappe.set_route("venta-rapida"));
		root.on("click", "[data-action='go-reconciliation']", () => frappe.set_route("conciliacion-bancos"));
		root.on("click", "[data-action='go-commissions']", () => frappe.set_route("comisiones-cima"));
		root.on("click", "[data-action='calc-commission']", () => this.openCommissionCalculator());
		root.on("click", "[data-action='go-clients']", () => frappe.set_route("clientes-consumo"));
		root.on("click", "[data-action='refresh']", () => this.loadNotes());
		root.on("click", "[data-notes-page]", (e) => this.loadNotes(Number(e.currentTarget.dataset.notesPage)));

		root.on("change", "#ne-filter-status, #ne-filter-seller, #ne-filter-from, #ne-filter-to", () => {
			this.filters.status = root.find("#ne-filter-status").val() || "";
			this.filters.seller = root.find("#ne-filter-seller").val() || "";
			this.filters.from_date = root.find("#ne-filter-from").val() || "";
			this.filters.to_date = root.find("#ne-filter-to").val() || "";
			this.loadNotes();
		});

		let timer = null;
		root.on("input", "#ne-filter-search", (e) => {
			clearTimeout(timer);
			timer = setTimeout(() => {
				this.filters.search = $(e.target).val() || "";
				this.loadNotes();
			}, 300);
		});

		root.on("click", "[data-pay-client]", (e) => {
			const cust = $(e.currentTarget).attr("data-pay-client");
			const seller = this.filters.seller || "";
			frappe.call({
				method: "cima_ve.api.delivery_notes.get_client_payment_context",
				args: { customer: cust, seller },
				freeze: true,
				freeze_message: "Cargando saldo del cliente...",
				callback: (r) => {
					if (Number(r.message?.pending_amount || 0) > 0.01) {
						this.openClientPaymentDialog(r.message, seller);
					} else {
						frappe.msgprint("Este cliente no tiene Notas de Entrega pendientes por cobrar.");
						this.loadNotes(1);
					}
				},
			});
		});

		root.on("click", "[data-doc-client]", (e) => {
			const cust = $(e.currentTarget).attr("data-doc-client");
			if (cust) this.openDocumentPreview({ customer: cust });
		});

		root.on("click", "[data-doc-dn]", (e) => {
			const dnName = $(e.currentTarget).attr("data-doc-dn");
			if (dnName) this.openDocumentPreview({ delivery_note: dnName });
		});

		root.on("click", "[data-revert-dn]", (e) => {
			const dnName = $(e.currentTarget).attr("data-revert-dn");
			const note = (this.data?.notes || []).find((n) => n.name === dnName);
			if (note) this.openRevertDialog(note);
		});

		root.on("click", "[data-undo-pay-dn]", (e) => {
			const dnName = $(e.currentTarget).attr("data-undo-pay-dn");
			const note = (this.data?.notes || []).find((n) => n.name === dnName);
			if (note) this.openUndoPaymentDialog(note);
		});

		root.on("click", "[data-warranty-dn]", (e) => {
			const dnName = $(e.currentTarget).attr("data-warranty-dn");
			const note = (this.data?.notes || []).find((n) => n.name === dnName);
			if (note) this.openWarrantyDialog(note);
		});

		root.on("click", "[data-share-dn]", (e) => {
			const dnName = $(e.currentTarget).attr("data-share-dn");
			const note = (this.data?.notes || []).find((n) => n.name === dnName);
			if (note) this.openShareSellersDialog(note);
		});

		root.on("click", "[data-attach-proof-client]", (e) => {
			const cust = $(e.currentTarget).attr("data-attach-proof-client");
			const client = (this.data?.clients || []).find((c) => c.customer === cust);
			if (client) this.openAttachProofDialog(client, "");
		});

		root.on("click", "[data-attach-proof-dn]", (e) => {
			const dnName = $(e.currentTarget).attr("data-attach-proof-dn");
			const client = (this.data?.clients || []).find((c) => (c.notes || []).some((n) => n.name === dnName));
			if (client) this.openAttachProofDialog(client, dnName);
		});

		root.on("click", "[data-remind-dn]", (e) => {
			const dnName = $(e.currentTarget).attr("data-remind-dn");
			if (dnName) this.openCreditReminderDialog(dnName);
		});

		root.on("click", "[data-show-all-client]", (e) => {
			const custName = $(e.currentTarget).attr("data-show-all-client") || "";
			this.filters.status = "";
			this.filters.seller = "";
			this.filters.from_date = "";
			this.filters.to_date = "";
			this.filters.search = custName;
			root.find("#ne-filter-status").val("");
			root.find("#ne-filter-seller").val("");
			root.find("#ne-filter-from").val("");
			root.find("#ne-filter-to").val("");
			root.find("#ne-filter-search").val(custName);
			this.loadNotes(1);
		});
	}

	loadNotes(page = 1) {
		const request = ++this.notesRequest;
		this.wrapper.find("#ne-clients-container").html(
			`<div class="cima-ne-card text-center text-muted p-4" role="status">Cargando notas de entrega...</div>`
		);
		frappe.call({
			method: "cima_ve.api.delivery_notes.get_delivery_notes",
			args: { ...this.filters, page, page_size: 25 },
			callback: (r) => {
				if (request !== this.notesRequest) return;
				if (!r.message) {
					this.wrapper.find("#ne-clients-container").html(
						`<div class="cima-ne-card text-center text-danger p-4">No se pudieron cargar las Notas de Entrega.</div>`
					);
					return;
				}
				this.data = r.message;
				this.applyRoleUi();
				this.renderSellerFilter();
				this.renderKpis();
				this.renderTable();
			},
			error: () => {
				if (request !== this.notesRequest) return;
				this.wrapper.find("#ne-clients-container").html(
					`<div class="cima-ne-card text-center text-danger p-4">Error al consultar Notas de Entrega. Verifica tu sesión o permisos.</div>`
				);
			},
		});
	}

	applyRoleUi() {
		const cfg = this.data?.config || {};
		const isAdmin = Boolean(cfg.is_admin);
		const isSharedPos = Boolean(cfg.is_shared_pos);
		const canFilterSellers = Boolean(cfg.can_filter_sellers || isAdmin);
		this.wrapper.find("#ne-btn-clients").toggle(isAdmin);
		this.wrapper.find("#ne-btn-reconciliation").toggle(isAdmin);
		this.wrapper.find("#ne-btn-commissions").toggle(isAdmin);
		this.wrapper.find("#ne-btn-calc-commission").toggle(isAdmin);
		this.wrapper.find("#ne-seller-filter-wrap").toggle(canFilterSellers);
		if (isAdmin) {
			this.wrapper.find("#ne-hero-title").text("Control de Notas de Entrega — Cima Electronic");
			this.wrapper.find("#ne-hero-subtitle").text(
				"Seguimiento de despachos pendientes de pago: registra pagos (con método e impuestos) o revierte una nota (solo admin)."
			);
		} else if (isSharedPos) {
			this.wrapper.find("#ne-hero-title").text("Caja Tienda — Notas de Entrega y Pagos");
			this.wrapper.find("#ne-hero-subtitle").text(
				"Consulta las notas emitidas, descarga comprobantes y registra abonos o pagos con captura (solo administración puede modificar o revertir notas)."
			);
		} else {
			this.wrapper.find("#ne-hero-title").text("Mis Notas de Entrega");
			this.wrapper.find("#ne-hero-subtitle").text(
				"Consulta las Notas de Entrega emitidas por tu usuario y registra tus pagos con comprobante."
			);
		}
	}

	renderSellerFilter() {
		const sel = this.wrapper.find("#ne-filter-seller");
		const cur = this.filters.seller || "";
		const sellers = this.data?.config?.sellers || [];
		const opts = [`<option value="">Todos</option>`].concat(
			sellers.map((s) => `<option value="${frappe.utils.escape_html(s.user)}">${frappe.utils.escape_html(s.fullname)}</option>`)
		);
		sel.html(opts.join("")).val(cur);
	}

	renderKpis() {
		const s = this.data?.summary || {};
		const cfg = this.data?.config || {};
		const showFinancials = cfg.show_financials !== false;
		const fx = cfg.exchange_rate || {};
		const fxRate = Number(fx.adjusted_rate || fx.bcv_rate || 0);
		const fxCard =
			fxRate > 0
				? `<div class="cima-ne-kpi" style="border-left:3px solid #2563eb;">
					<div class="cima-ne-kpi-label">Tasa Ajustada (BCV + Brecha ${Number(fx.applied_brecha_pct || 0).toFixed(1)}%)</div>
					<div class="cima-ne-kpi-val" style="color:#1d4ed8;">Bs. ${fxRate.toFixed(2)}</div>
					<div class="cima-ne-kpi-sub">BCV ${Number(fx.bcv_rate || 0).toFixed(2)} · Binance ${Number(fx.binance_usdt_rate || 0).toFixed(2)}</div>
				</div>`
				: "";
		const commissionCard = showFinancials
			? `<div class="cima-ne-kpi" style="border-left:3px solid #7c3aed;">
				<div class="cima-ne-kpi-label">Comisión Vendedor (Filtro)</div>
				<div class="cima-ne-kpi-val" style="color:#6d28d9;">$${Number(s.filtered_commission || 0).toFixed(2)}</div>
				<div class="cima-ne-kpi-sub">En $: $${Number(s.filtered_commission_usd || 0).toFixed(2)} · En Bs: ${this.formatBs(s.filtered_commission_bs || 0)}</div>
			</div>`
			: "";
		const marginSub = showFinancials
			? `<div class="cima-ne-kpi-sub">Margen filtro: $${Number(s.filtered_margin || 0).toFixed(2)}</div>`
			: `<div class="cima-ne-kpi-sub">En filtro actual</div>`;
		this.wrapper.find("#ne-kpis").html(`
			<div class="cima-ne-kpi">
				<div class="cima-ne-kpi-label">Pendientes por Cobrar</div>
				<div class="cima-ne-kpi-val" style="color:#b45309;">$${Number(s.pending_total || 0).toFixed(2)}</div>
				<div class="cima-ne-kpi-sub">${s.pending_count || 0} notas activas${Number(s.overdue_count || 0) > 0 ? ` · <span style="color:#b91c1c;font-weight:700;">${s.overdue_count} vencidas</span>` : ""}</div>
			</div>
			<div class="cima-ne-kpi">
				<div class="cima-ne-kpi-label">Pagadas</div>
				<div class="cima-ne-kpi-val" style="color:#15803d;">$${Number(s.paid_total || 0).toFixed(2)}</div>
				<div class="cima-ne-kpi-sub">${s.paid_count || 0} notas liquidadas</div>
			</div>
			<div class="cima-ne-kpi">
				<div class="cima-ne-kpi-label">Canceladas (Stock Devuelto)</div>
				<div class="cima-ne-kpi-val" style="color:#b91c1c;">$${Number(s.cancelled_total || 0).toFixed(2)}</div>
				<div class="cima-ne-kpi-sub">${s.cancelled_count || 0} notas anuladas</div>
			</div>
			${commissionCard}
			<div class="cima-ne-kpi">
				<div class="cima-ne-kpi-label">Total Notas</div>
				<div class="cima-ne-kpi-val">${s.total_count || 0}</div>
				${marginSub}
			</div>
			${fxCard}
		`);
	}

	renderTable() {
		const cfg = this.data?.config || {};
		const isAdmin = Boolean(cfg.is_admin);
		const showFinancials = cfg.show_financials !== false;
		const clients = this.data?.clients || [];
		const container = this.wrapper.find("#ne-clients-container");
		if (!clients.length) {
			container.html(`<div class="cima-ne-card text-center text-muted p-4">No hay Notas de Entrega para los filtros seleccionados.</div>`);
			return;
		}

		const fx = this.data?.config?.exchange_rate || {};
		const fxRate = Number(fx.adjusted_rate || fx.bcv_rate || 0);
		const renderProofLink = (url, seenProofs) => {
			const href = String(url || "").trim();
			const isLocalPath = href.startsWith("/") && !href.startsWith("//") && !href.includes("\\");
			const isHttpUrl = /^https?:\/\/[^\\/?#\s]+(?:[/?#][^\s]*)?$/i.test(href);
			if (!href || /[\u0000-\u001f\u007f]/.test(href) || (!isLocalPath && !isHttpUrl) || seenProofs.has(href)) return "";
			seenProofs.add(href);
			return ` · <a href="${frappe.utils.escape_html(href)}" data-cima-capture-url="${frappe.utils.escape_html(href)}" data-cima-title="Capture de pago">📎 Ver captura</a>`;
		};

		const cardsHtml = clients
			.map((client) => {
				const notes = client.notes || [];
				const filteredPendingUsd = Number(client.pending_amount || 0);
				const realPendingUsd =
					client.real_pending_amount !== undefined && client.real_pending_amount !== null
						? Number(client.real_pending_amount || 0)
						: filteredPendingUsd;
				const pendingUsd = Math.max(realPendingUsd, filteredPendingUsd);
				const hiddenNotesCount = Number(client.hidden_notes_count || 0);
				const hiddenPendingUsd = Number(client.hidden_pending_amount || 0);
				const realTotalCount = Number(client.real_total_notes_count || client.total_notes_count || notes.length);
				const visibleActiveCount = notes.filter((n) => n.ve_ne_estado !== "Cancelada").length;
				const pendingBsHtml = fxRate > 0 && pendingUsd > 0.01 ? ` <span class="text-muted small">(${this.formatBs(pendingUsd * fxRate)})</span>` : "";
				const overdueBadge =
					Number(client.overdue_count || 0) > 0
						? `<span class="label" style="background:#fee2e2;color:#991b1b;border:1px solid #fecaca;font-size:11px;font-weight:700;">${client.overdue_count} VENCIDA(S) · $${Number(client.overdue_total || 0).toFixed(2)}</span>`
						: "";
				const canPayClient = pendingUsd > 0.01;
				const hasPaidNotes = notes.some((n) => n.ve_ne_estado === "Pagada" || n.ve_ne_estado === "Pago Parcial");
				const filterNoticeHtml =
					hiddenNotesCount > 0 || hiddenPendingUsd > 0.01
						? `<div class="mb-2" style="background:#fffbeb;border:1px solid #fcd34d;color:#92400e;border-radius:8px;padding:7px 10px;font-size:12px;display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
							<span>⚠️ <strong>Filtro activo:</strong> viendo <strong>${visibleActiveCount}</strong> de <strong>${realTotalCount}</strong> nota(s) activas de este cliente${hiddenPendingUsd > 0.01 ? ` · Hay <strong>$${hiddenPendingUsd.toFixed(2)}</strong> pendiente(s) en nota(s) ocultas por el filtro (vendedor, estado o fecha)` : ` (${hiddenNotesCount} nota(s) oculta(s) por vendedor, estado o fecha)`}.</span>
							<button type="button" class="btn btn-xs btn-warning" data-show-all-client="${frappe.utils.escape_html(client.customer_name || client.customer)}">Ver las ${realTotalCount} notas reales</button>
						</div>`
						: "";

				const rowsHtml = notes
					.map((n) => {
						const itemsText = (n.items || [])
							.slice(0, 4)
							.map((it) => {
								const orig = Number(it.price_list_rate || 0);
								const rate = Number(it.rate || 0);
								const hasDisc = Boolean(it.has_discount || Number(it.discount_percentage || 0) > 0 || (orig > 0 && rate < orig - 0.0001));
								const discHtml = hasDisc
									? ` <del class="text-muted">$${orig.toFixed(2)}</del> <strong>$${rate.toFixed(2)}</strong> <span class="label" style="background:#fef3c7;color:#92400e;border:1px solid #fde68a;font-size:10px;">Descuento</span>`
									: ` <span class="text-muted">($${rate.toFixed(2)})</span>`;
								return `${Number(it.qty)}x ${frappe.utils.escape_html(it.item_name || it.item_code)}${discHtml}`;
							})
							.join("<br>");
						const moreItems = (n.items || []).length > 4 ? `<div class="text-muted small">+${n.items.length - 4} más</div>` : "";
						const badgeClass =
							n.ve_ne_estado === "Pagada"
								? "cima-ne-badge-pagada"
								: n.ve_ne_estado === "Pago Parcial"
								? "cima-ne-badge-parcial"
								: n.ve_ne_estado === "Cancelada"
								? "cima-ne-badge-cancelada"
								: "cima-ne-badge-pendiente";

						const seenProofs = new Set();
						const noteProofLink = renderProofLink(n.ve_ne_comprobante_url, seenProofs);
						const history = Array.isArray(n.payment_history) ? n.payment_history : [];
						const historyHtml = history.length
							? `<div class="mt-1 pt-1" style="border-top:1px dashed #cbd5e1;">` +
							  history
									.map((h, idx) => {
										const proofLink = renderProofLink(h.screenshot_url, seenProofs);
										const hBs = Number(h.amount_bs || 0) > 0 ? ` (${this.formatBs(h.amount_bs)})` : "";
										return `<div class="text-muted" style="font-size:11px;">#${idx + 1}: <strong>$${Number(h.amount || 0).toFixed(2)}${hBs}</strong> · ${frappe.utils.escape_html(h.method || "")}${h.reference ? ` (Ref: ${frappe.utils.escape_html(h.reference)})` : ""}${proofLink}</div>`;
									})
									.join("") +
							  `</div>`
							: "";

						let resolutionHtml = `<span class="text-muted small">Sin procesar</span>`;
						if (n.ve_ne_estado === "Pagada" || n.ve_ne_estado === "Pago Parcial") {
							const paidBsText = Number(n.paid_bs || 0) > 0 ? ` (${this.formatBs(n.paid_bs)})` : "";
							resolutionHtml = `
								<div class="small">
									<div>Pagado: <strong>$${Number(n.paid_amount || 0).toFixed(2)}${paidBsText}</strong> · Resta: <strong>$${Number(n.remaining_amount || 0).toFixed(2)}</strong></div>
									<strong>${frappe.utils.escape_html(n.ve_ne_metodo_pago || "-")}</strong>
									${n.ve_ne_factura && isAdmin ? `<br><a href="/app/sales-invoice/${encodeURIComponent(n.ve_ne_factura)}">${frappe.utils.escape_html(n.ve_ne_factura)}</a>` : ""}
									${historyHtml}
								</div>
							`;
						} else if (n.ve_ne_estado === "Cancelada") {
							resolutionHtml = `<div class="small text-danger"><strong>Cancelada</strong>${n.ve_ne_motivo_cancelacion ? `<br>${frappe.utils.escape_html(n.ve_ne_motivo_cancelacion)}` : ""}</div>`;
						}
						if (noteProofLink) resolutionHtml += `<div class="small">${noteProofLink}</div>`;

						const isPaidOrPartial = n.ve_ne_estado === "Pagada" || n.ve_ne_estado === "Pago Parcial";
						const isPendingOrPartial = n.ve_ne_estado === "Pendiente" || n.ve_ne_estado === "Pago Parcial";
						const canWarranty = Boolean(cfg.can_process_warranty || isAdmin) && n.ve_ne_estado !== "Cancelada";
						const canShareSellers = Boolean(cfg.can_edit_shared_sellers || isAdmin) && n.ve_ne_estado !== "Cancelada";
						const canRevert = isAdmin && n.ve_ne_estado !== "Cancelada";
						const canUndoPayment = isAdmin && isPaidOrPartial;
						const actionsHtml = `
							<div class="cima-ne-actions">
								<button type="button" class="btn btn-xs btn-default" data-doc-dn="${frappe.utils.escape_html(n.name)}" title="Generar documento imprimible">📄 Documento</button>
								${isPendingOrPartial ? `<button type="button" class="btn btn-xs btn-default" data-remind-dn="${frappe.utils.escape_html(n.name)}" title="Enviar recordatorio de pago por WhatsApp y Correo">🔔 Recordar</button>` : ""}
								${canWarranty ? `<button type="button" class="btn btn-xs btn-info" data-warranty-dn="${frappe.utils.escape_html(n.name)}" title="Registrar cambio por garantía (mueve unidad dañada a Garantías / Defectuosos y descuenta el reemplazo sin afectar pagos ni comisiones)">🔁 Garantía</button>` : ""}
								${canShareSellers ? `<button type="button" class="btn btn-xs btn-default" data-share-dn="${frappe.utils.escape_html(n.name)}" title="Compartir esta venta entre 2 vendedores o ajustar su % de comisión">🤝 Compartir</button>` : ""}
								${isPaidOrPartial ? `<button type="button" class="btn btn-xs btn-default" data-attach-proof-dn="${frappe.utils.escape_html(n.name)}" title="Adjuntar o cambiar captura de pago">📎 Capture</button>` : ""}
								${canUndoPayment ? `<button type="button" class="btn btn-xs btn-warning" data-undo-pay-dn="${frappe.utils.escape_html(n.name)}" title="Anula solo el pago y deja la nota Pendiente sin borrar productos">↩️ Deshacer pago</button>` : ""}
								${canRevert ? `<button type="button" class="btn btn-xs btn-danger" data-revert-dn="${frappe.utils.escape_html(n.name)}">Revertir</button>` : ""}
							</div>
						`;

						let commissionCellHtml = `<span class="text-muted small">Sin comisión</span>`;
						if (n.ve_ne_estado === "Cancelada") {
							commissionCellHtml = `<span class="text-muted small">Anulada ($0.00)</span>`;
						} else if (n.commission_excluded) {
							commissionCellHtml = `<span class="text-muted small">Sin comisión</span>`;
						} else if (n.commission_option || Number(n.commission_pct || 0) > 0) {
							const optLabel = n.commission_option || `${Number(n.commission_pct || 0).toFixed(0)}%`;
							const cUsd = Number(n.commission_usd || 0);
							const cBs = Number(n.commission_bs || 0);
							const splitLine = (cUsd > 0 || cBs > 0)
								? `<div style="font-size:11px;color:#0f766e;">$${cUsd.toFixed(2)} + ${this.formatBs(cBs)}</div>`
								: "";
							let svcPartsLine = "";
							if (n.has_service_parts || n.commission_basis === "margin") {
								const partsCost = Number(n.service_parts_total_cost || 0);
								const marginVal = Number(n.margin_amount || 0);
								const tipParts = [];
								if (n.internal_parts_detail) {
									tipParts.push(`Inventario${n.internal_parts_stock_entry ? ` (${n.internal_parts_stock_entry})` : ""}: ${n.internal_parts_detail}`);
								}
								if (Number(n.external_part_cost || 0) > 0) {
									tipParts.push(`Externo ($${Number(n.external_part_cost).toFixed(2)}): ${n.external_part_detail || "Sin detalle"}`);
								}
								const tipEsc = frappe.utils.escape_html(tipParts.join(" | "));
								const detailSub = tipParts.length
									? `<div style="font-size:10px;color:#64748b;max-width:190px;white-space:normal;">${tipEsc}</div>`
									: "";
								svcPartsLine = `
									<div style="font-size:10.5px;color:#0f766e;margin-top:2px;" title="${tipEsc}">
										🔧 Repuesto: -$${partsCost.toFixed(2)} · <strong>Margen: $${marginVal.toFixed(2)}</strong>
									</div>
									${detailSub}
								`;
							}
							commissionCellHtml = `
								<div class="small">
									<span class="label" style="background:#ede9fe;color:#5b21b6;border:1px solid #ddd6fe;font-size:10px;">${frappe.utils.escape_html(optLabel)}</span>
									<div style="color:#5b21b6;font-weight:700;margin-top:2px;">$${Number(n.commission_amount || 0).toFixed(2)}</div>
									${splitLine}
									${svcPartsLine}
								</div>
							`;
						}

						const dueDateStr = n.ve_ne_fecha_vencimiento || "";
						const dueHtml = dueDateStr
							? `<div class="small ${n.is_overdue ? "text-danger font-weight-bold" : "text-muted"}">Vence: ${frappe.utils.escape_html(dueDateStr)}${n.is_overdue ? ` (VENCIDA ${n.days_overdue}d)` : ""}</div>`
							: "";
						const originBadge =
							n.ve_ne_origen === "Tienda Web"
								? `<div><span class="label" style="background:#dbeafe;color:#1e40af;font-size:10px;">Tienda Web</span></div>`
								: n.ve_ne_origen === "MercadoLibre" || String(n.canal_venta || "").toLowerCase().includes("mercado")
									? `<div><span class="label" style="background:#fef9c3;color:#854d0e;font-size:10px;">MercadoLibre</span></div>`
									: "";
						const noteDiscBadge = n.has_discount
							? `<div class="mt-1"><span class="label" style="background:#fef3c7;color:#92400e;border:1px solid #fde68a;font-size:10px;">Con descuento</span></div>`
							: "";
						const frozenBs = Number(n.total_bs || n.paid_bs || 0);
						const histBsHtml = n.ve_ne_estado === "Pagada" && frozenBs > 0
							? `<div class="small text-muted" title="Referencia histórica congelada">${this.formatBs(frozenBs)} <span style="font-size:10px;">(hist.)</span></div>`
							: "";

						const noteTitleHtml = isAdmin
							? `<a href="/app/delivery-note/${encodeURIComponent(n.name)}"><strong>${frappe.utils.escape_html(n.name)}</strong></a>`
							: `<strong>${frappe.utils.escape_html(n.name)}</strong>`;
						const sellerCellHtml = n.is_shared_sale && n.co_seller_name
							? `<div><strong>${frappe.utils.escape_html(n.seller_name || n.seller_user || "")}</strong> <span class="text-muted small">(${Number(n.seller_share_pct || 50)}%)</span></div>
							   <div class="small" style="color:#5b21b6;font-weight:600;">🤝 + ${frappe.utils.escape_html(n.co_seller_name)} (${Number(n.co_seller_share_pct || 50)}%)</div>`
							: frappe.utils.escape_html(n.seller_name || n.seller_user || "");
						return `
							<tr>
								<td>${noteTitleHtml}${originBadge}</td>
								<td>${frappe.utils.escape_html(n.posting_date || "")}${dueHtml}</td>
								<td>${sellerCellHtml}</td>
								<td class="small">${itemsText}${moreItems}${noteDiscBadge}</td>
								<td class="text-right font-weight-bold">$${Number(n.total_to_pay || n.amount || 0).toFixed(2)}${histBsHtml}<div class="small text-muted">Resta: $${Number(n.remaining_amount || 0).toFixed(2)}</div></td>
								${showFinancials ? `<td>${commissionCellHtml}</td>` : ""}
								<td><span class="cima-ne-badge ${badgeClass}">${frappe.utils.escape_html(n.ve_ne_estado)}</span></td>
								<td>${resolutionHtml}</td>
								<td>${actionsHtml}</td>
							</tr>
						`;
					})
					.join("");

				return `
					<div class="cima-ne-card mb-3" style="border-left:4px solid ${Number(client.overdue_count || 0) > 0 ? "#dc2626" : canPayClient ? "#2563eb" : "#16a34a"};">
						<div class="d-flex justify-content-between align-items-center flex-wrap mb-2" style="gap:10px;">
							<div>
								<h4 style="margin:0;font-weight:700;">${frappe.utils.escape_html(client.customer_name || client.customer)} ${overdueBadge}</h4>
								<div class="small text-muted">
									${client.customer_email ? `📧 ${frappe.utils.escape_html(client.customer_email)} · ` : ""}
									${client.customer_phone ? `📱 ${frappe.utils.escape_html(client.customer_phone)} · ` : ""}
									${client.total_notes_count} nota(s) (${client.pending_notes_count} pendiente(s), ${client.paid_notes_count} pagada(s))
									${client.oldest_due_date ? ` · Vence más próxima: <strong>${frappe.utils.escape_html(client.oldest_due_date)}</strong>` : ""}
								</div>
							</div>
							<div class="d-flex align-items-center flex-wrap" style="gap:10px;">
								<div class="text-right">
									<div class="small text-muted">Saldo Pendiente Real</div>
									<div style="font-size:17px;font-weight:800;color:${canPayClient ? "#1d4ed8" : "#15803d"};">$${pendingUsd.toFixed(2)}${pendingBsHtml}</div>
								</div>
								<button type="button" class="btn btn-sm btn-default" data-doc-client="${frappe.utils.escape_html(client.customer)}">📄 Documento Cliente</button>
								${hasPaidNotes ? `<button type="button" class="btn btn-sm btn-info" data-attach-proof-client="${frappe.utils.escape_html(client.customer)}">📎 Adjuntar Comprobante</button>` : ""}
								${canPayClient ? `<button type="button" class="btn btn-sm btn-success" data-pay-client="${frappe.utils.escape_html(client.customer)}">💳 Registrar Pago Cliente</button>` : `<span class="label label-success">Al día</span>`}
							</div>
						</div>
						${filterNoticeHtml}
						<div class="table-responsive">
							<table class="table table-bordered table-hover table-sm mb-0">
								<thead>
									<tr>
										<th>Nota (FIFO)</th>
										<th>Fecha</th>
										<th>Vendedor</th>
										<th>Productos</th>
										<th class="text-right">Monto / Saldo</th>
										${showFinancials ? `<th>Comisión ($ / Bs)</th>` : ""}
										<th>Estado</th>
										<th>Pagos / Factura</th>
										<th>Acciones</th>
									</tr>
								</thead>
								<tbody>${rowsHtml}</tbody>
							</table>
						</div>
					</div>
				`;
			})
			.join("");

		const { page = 1, pages = 1, total = 0 } = this.data?.pagination || {};
		const pagination = pages > 1 ? `
			<nav class="d-flex justify-content-center align-items-center flex-wrap mb-3" style="gap:10px;" aria-label="Páginas de Notas de Entrega">
				<button type="button" class="btn btn-sm btn-default" data-notes-page="${page - 1}" ${page <= 1 ? "disabled" : ""}>Anterior</button>
				<span class="text-muted" aria-live="polite">Página ${page} de ${pages} · ${total} notas</span>
				<button type="button" class="btn btn-sm btn-default" data-notes-page="${page + 1}" ${page >= pages ? "disabled" : ""}>Siguiente</button>
			</nav>` : "";
		container.html(pagination + cardsHtml);
	}

	formatBs(amount) {
		return `Bs. ${Number(amount || 0).toLocaleString("es-VE", {
			minimumFractionDigits: 2,
			maximumFractionDigits: 2,
		})}`;
	}

	getDestinationBanks() {
		return (
			this.data?.config?.destination_banks || [
				"Banfanb",
				"Bancamiga",
				"BNC",
				"Punto de Venta",
				"Zelle",
				"Binance USDT",
				"Mercantil Panamá",
				"Zinli",
				"PayPal",
				"Cashea",
				"Efectivo USD",
				"Efectivo Bs",
			]
		);
	}

	suggestDestinationBank(method) {
		const low = String(method || "").trim().toLowerCase();
		if (!low) return "";
		if (low.includes("banfanb")) return "Banfanb";
		if (low.includes("bancamiga")) return "Bancamiga";
		if (low.includes("bnc")) return "BNC";
		if (low.includes("punto") || low.includes("pos")) return "Punto de Venta";
		if (low.includes("zelle")) return "Zelle";
		if (low.includes("binance") || low.includes("usdt")) return "Binance USDT";
		if (low.includes("mercantil") && low.includes("panam")) return "Mercantil Panamá";
		if (low.includes("zinli")) return "Zinli";
		if (low.includes("paypal")) return "PayPal";
		if (low.includes("cashea")) return "Cashea";
		if (low.includes("efectivo") && (low.includes("bs") || low.includes("bol"))) return "Efectivo Bs";
		if (low.includes("efectivo") || /\bcash\b/.test(low)) return "Efectivo USD";
		return "";
	}

	readFileAsDataUrl(file) {
		return new Promise((resolve, reject) => {
			const reader = new FileReader();
			reader.onload = () => resolve(String(reader.result || ""));
			reader.onerror = () => reject(new Error("read_error"));
			reader.readAsDataURL(file);
		});
	}

	renderDuplicateWarning(matches) {
		if (!Array.isArray(matches) || !matches.length) return "";
		const items = matches
			.slice(0, 3)
			.map(
				(m) =>
					`<li><strong>${frappe.utils.escape_html(m.name || "")}</strong> · ${frappe.utils.escape_html(m.destination_bank || "")} · ${frappe.utils.escape_html(m.receipt_date || "")} · ${frappe.utils.escape_html(m.customer_name || "")} ($${Number(m.amount_usd || 0).toFixed(2)})</li>`
			)
			.join("");
		return `
			<div style="background:#fef2f2;border:1px solid #fecaca;color:#991b1b;border-radius:8px;padding:8px 10px;font-size:12px;margin-top:6px;">
				<strong>⚠️ Alerta de referencia duplicada:</strong> Esta referencia ya aparece en otro pago registrado:
				<ul style="margin:4px 0 0 18px;padding:0;">${items}</ul>
				<div style="margin-top:4px;">Verifica que no estés cargando el mismo capture dos veces.</div>
			</div>
		`;
	}

	openClientPaymentDialog(client, seller) {
		const cfg = this.data?.config || {};
		const fx = cfg.exchange_rate || {};
		const fxRate = Number(fx.adjusted_rate || fx.bcv_rate || 0);
		const ivaRate = Number(cfg.iva_rate || 16);
		const igtfRate = Number(cfg.igtf_rate || 3);
		const methods = cfg.payment_methods || ["Efectivo USD", "Pago Móvil / Bs", "Zelle", "Binance Pay"];
		const methodCurrencies = cfg.payment_method_currencies || {};
		const destinationBanks = this.getDestinationBanks();
		const pendingNotes = (client.notes || []).filter(
			(n) => (n.ve_ne_estado === "Pendiente" || n.ve_ne_estado === "Pago Parcial") && Number(n.remaining_amount || 0) > 0.01
		);
		const totalPending = Number(client.pending_amount || 0);
		const todayIso = frappe.datetime.get_today();

		let cachedFile = null;
		let cachedFileB64 = "";
		let aiExtracted = false;
		let origAmtManualOrAi = false;
		let dupCheckTimer = null;

		const isCashMethod = (method) => {
			const lower = String(method || "").trim().toLowerCase();
			return lower.includes("efectivo") || /\bcash\b/.test(lower);
		};
		const isCasheaMethod = (method) => String(method || "").trim().toLowerCase().includes("cashea");
		const casheaInitialMethods = methods.filter((m) => !isCasheaMethod(m));
		if (!casheaInitialMethods.length) {
			casheaInitialMethods.push("Pago Móvil", "Punto de Venta", "Efectivo USD", "Efectivo Bs");
		}
		const defaultCasheaInitialMethod =
			casheaInitialMethods.find((m) => m.toLowerCase().includes("móvil") || m.toLowerCase().includes("movil")) ||
			casheaInitialMethods[0];
		let casheaInitManual = false;

		const d = new frappe.ui.Dialog({
			title: `Registrar Pago Cliente — ${client.customer_name || client.customer}`,
			size: "large",
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "client_info",
					options: `<div class="mb-2"><strong>Cliente:</strong> ${frappe.utils.escape_html(client.customer_name || client.customer)} · <strong>Saldo pendiente total:</strong> $${totalPending.toFixed(2)} · <strong>${pendingNotes.length} nota(s) pendientes</strong> (se aplicará a las más antiguas primero).</div>`,
				},
				{
					label: "Método de Pago",
					fieldname: "payment_method",
					fieldtype: "Select",
					options: methods.join("\n"),
					default: methods[0],
					reqd: 1,
				},
				{
					label: "Monto total a aplicar ($)",
					fieldname: "paid_amount",
					fieldtype: "Float",
					reqd: 1,
					default: totalPending,
					description: "Para ventas Cashea deja el 100% del total de la factura; abajo se divide Inicial + Financiado Cashea.",
				},
				{
					fieldtype: "Column Break",
					fieldname: "cb_top_1",
				},
				{
					label: `Aplica IVA (${ivaRate}%)`,
					fieldname: "apply_iva",
					fieldtype: "Check",
					default: 0,
				},
				{
					label: `Aplica IGTF (${igtfRate}% Divisas)`,
					fieldname: "apply_igtf",
					fieldtype: "Check",
					default: 0,
				},
				{
					fieldtype: "Section Break",
					fieldname: "sb_cashea_split",
					label: "Pago Dividido Cashea (Inicial en Tienda + Saldo Financiado)",
					hidden: 1,
				},
				{
					fieldtype: "HTML",
					fieldname: "cashea_split_banner",
					options: `
						<div style="background:#eef2ff;border:1px solid #c7d2fe;border-radius:8px;padding:9px 12px;margin-bottom:8px;color:#312e81;font-size:12px;">
							<div><strong>💡 Estándar Cashea (Conciliación + Comisiones):</strong> Deja arriba el <strong>100% del total de la venta</strong>. Aquí registra la <strong>inicial pagada en tienda</strong> (ej. 40% por Pago Móvil/Punto/Efectivo) y el sistema registrará automáticamente el resto en cuenta <strong>Cashea</strong> para que la nota quede <strong>Pagada</strong> al instante.</div>
							<div style="margin-top:6px;display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
								<span>Porcentaje inicial rápido:</span>
								<button type="button" class="btn btn-xs btn-default ne-cashea-pct" data-pct="40">40%</button>
								<button type="button" class="btn btn-xs btn-default ne-cashea-pct" data-pct="50">50%</button>
								<button type="button" class="btn btn-xs btn-default ne-cashea-pct" data-pct="60">60%</button>
							</div>
						</div>
					`,
				},
				{
					label: "Dividir automáticamente: Inicial en tienda + Resto financiado por Cashea",
					fieldname: "cashea_split_enabled",
					fieldtype: "Check",
					default: 1,
				},
				{
					label: "Método real de la inicial (en tienda)",
					fieldname: "cashea_initial_method",
					fieldtype: "Select",
					options: casheaInitialMethods.join("\n"),
					default: defaultCasheaInitialMethod,
				},
				{
					fieldtype: "Column Break",
					fieldname: "cb_cashea_1",
				},
				{
					label: "Monto inicial pagado en tienda ($)",
					fieldname: "cashea_initial_amount",
					fieldtype: "Float",
					default: Number((totalPending * 0.4).toFixed(2)),
					description: "Ej. 40% inicial que el cliente pagó hoy en tienda.",
				},
				{
					label: "Referencia Orden Cashea (opcional)",
					fieldname: "cashea_order_reference",
					fieldtype: "Data",
					description: "Si lo dejas vacío se usará '<Ref. inicial>-CASHEA'.",
				},
				{
					fieldtype: "Section Break",
					fieldname: "sb_capture",
					label: "Comprobante y Datos para Conciliación Bancaria",
				},
				{
					fieldtype: "HTML",
					fieldname: "screenshot_box",
					options: `
						<div class="form-group" id="ne-screenshot-group" style="margin-bottom:10px;">
							<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
								<label class="control-label small" id="ne-screenshot-label" style="margin-bottom:4px;">Foto / Captura de Pantalla / Comprobante</label>
								<button type="button" class="btn btn-xs btn-default" id="ne-btn-reread-ai" style="display:none;">✨ Releer capture con IA</button>
							</div>
							<input type="file" id="ne-payment-screenshot" class="form-control input-sm" accept="image/*,.pdf" />
							<div id="ne-screenshot-preview" class="small text-muted mt-1"></div>
							<div id="ne-ai-status" class="mt-1"></div>
						</div>
					`,
				},
				{
					label: "Banco / Cuenta Receptora (donde cayó el dinero)",
					fieldname: "destination_bank",
					fieldtype: "Select",
					options: ["", ...destinationBanks].join("\n"),
					default: this.suggestDestinationBank(methods[0]),
					description: "Cuenta de CIMA donde ingresó el pago (Banfanb, Bancamiga, BNC, Punto de Venta, Zelle, Binance USDT, Mercantil Panamá, Zinli, PayPal, etc.).",
				},
				{
					label: "Fecha real del pago (Capture)",
					fieldname: "receipt_date",
					fieldtype: "Date",
					default: todayIso,
					reqd: 1,
				},
				{
					label: "Banco Emisor (desde donde pagó el cliente)",
					fieldname: "sender_bank",
					fieldtype: "Data",
					description: "Ej. Banesco, BDV, Mercantil, Provincial, Chase...",
				},
				{
					fieldtype: "Column Break",
					fieldname: "cb_rec_2",
				},
				{
					label: "Número de Referencia Exacto",
					fieldname: "reference",
					fieldtype: "Data",
					description: "Número de referencia o confirmación del capture (sin espacios).",
				},
				{
					label: "Monto exacto del capture",
					fieldname: "amount_original",
					fieldtype: "Float",
					default: totalPending,
					description: "Monto exacto reflejado en el comprobante bancario (en Bs o USD según corresponda).",
				},
				{
					label: "Moneda del capture",
					fieldname: "currency_original",
					fieldtype: "Select",
					options: "VES\nUSD",
					default: (methodCurrencies[methods[0]] || "USD") === "Bs" ? "VES" : "USD",
				},
				{
					fieldtype: "Section Break",
					fieldname: "sb_verify",
				},
				{
					fieldtype: "HTML",
					fieldname: "verify_box",
					options: `
						<div id="ne-dup-ref-warn"></div>
						<div id="ne-verify-box" style="background:#fffbeb;border:2px solid #f59e0b;border-radius:10px;padding:10px 12px;margin-top:6px;">
							<label style="display:flex;align-items:flex-start;gap:8px;cursor:pointer;margin:0;font-weight:700;color:#92400e;font-size:12.5px;">
								<input type="checkbox" id="ne-seller-verified" style="margin-top:2px;transform:scale(1.15);" />
								<span>Confirmo que revisé y verifiqué contra el capture: el <u>banco receptor</u>, la <u>fecha real del pago</u>, el <u>número de referencia exacto</u> y el <u>monto</u>.</span>
							</label>
							<div class="small" style="color:#b45309;margin:4px 0 0 22px;">Control de seguridad obligatorio antes de registrar pagos electrónicos (tanto si los llenó la IA como manualmente).</div>
						</div>
					`,
				},
				{
					fieldtype: "HTML",
					fieldname: "totals_preview",
					options: "",
				},
			],
			primary_action_label: "Registrar Pago (FIFO)",
			primary_action: async (values) => {
				const payAmt = Number(values.paid_amount);
				if (isNaN(payAmt) || payAmt <= 0) {
					frappe.msgprint("Ingresa un monto válido mayor que 0.");
					return;
				}
				const casheaMode = isCasheaMethod(values.payment_method);
				const casheaSplit = casheaMode && Boolean(values.cashea_split_enabled);
				const effectiveMethod = casheaSplit
					? String(values.cashea_initial_method || defaultCasheaInitialMethod).trim()
					: String(values.payment_method || "").trim();
				const isCash = isCashMethod(effectiveMethod);
				const requireCapture = casheaMode || !isCash;

				let casheaInitAmt = 0;
				if (casheaSplit) {
					casheaInitAmt = Number(values.cashea_initial_amount);
					if (isNaN(casheaInitAmt) || casheaInitAmt <= 0) {
						frappe.msgprint("Ingresa el monto inicial pagado en tienda ($) mayor que 0.");
						return;
					}
					if (casheaInitAmt >= payAmt - 0.009) {
						frappe.msgprint(
							"El monto inicial debe ser menor al total de la factura para dividir con Cashea. " +
								"Si el cliente pagó el 100% en tienda, selecciona ese método directamente."
						);
						return;
					}
				}

				let screenshotUrl = "";
				const fileInput = d.$wrapper.find("#ne-payment-screenshot")[0];
				const file = (fileInput && fileInput.files && fileInput.files[0]) || cachedFile;
				if (requireCapture && !file) {
					frappe.msgprint(
						casheaSplit
							? "Debes adjuntar el comprobante de pago / orden Cashea antes de registrar."
							: "Debes adjuntar la foto o captura del comprobante de pago antes de registrar este pago."
					);
					return;
				}
				const destBank = String(values.destination_bank || "").trim();
				if (!isCash && !destBank) {
					frappe.msgprint("Selecciona el Banco / Cuenta Receptora donde ingresó el pago.");
					return;
				}
				const cleanRef = String(values.reference || "").trim();
				if (!isCash && !cleanRef) {
					frappe.msgprint("Ingresa el número de referencia o confirmación exacto del comprobante.");
					return;
				}
				const verified = d.$wrapper.find("#ne-seller-verified").is(":checked");
				if (requireCapture && !verified) {
					frappe.msgprint("Debes marcar la casilla de confirmación de seguridad verificando que banco, fecha, referencia y monto coinciden con el capture.");
					d.$wrapper.find("#ne-verify-box").css("border-color", "#dc2626");
					return;
				}
				if (file && pendingNotes.length) {
					if (file.size > 5 * 1024 * 1024) {
						frappe.msgprint("El comprobante supera el tamaño máximo permitido de 5 MB.");
						return;
					}
					try {
						const b64 = cachedFileB64 && cachedFile === file ? cachedFileB64 : await this.readFileAsDataUrl(file);
						const up = await frappe.call({
							method: "cima_ve.api.delivery_notes.upload_delivery_note_payment_proof",
							args: {
								delivery_note: pendingNotes[0].name,
								file_name: file.name,
								file_data_base64: b64,
							},
						});
						if (up && up.message && up.message.file_url) {
							screenshotUrl = up.message.file_url;
						}
					} catch (err) {
						const detail = err?.message || err?._server_messages || "";
						frappe.msgprint(`Error al subir la captura.${detail ? ` (${frappe.utils.escape_html(String(detail))})` : ""}`);
						return;
					}
				}
				if (casheaSplit) {
					frappe.call({
						method: "cima_ve.api.delivery_notes.register_cashea_split_payment",
						args: {
							customer: client.customer,
							total_amount: payAmt,
							initial_amount: casheaInitAmt,
							initial_method: effectiveMethod,
							initial_destination_bank: destBank || this.suggestDestinationBank(effectiveMethod),
							apply_iva: values.apply_iva ? 1 : 0,
							apply_igtf: values.apply_igtf ? 1 : 0,
							reference: isCash ? "" : cleanRef,
							cashea_reference: String(values.cashea_order_reference || "").trim(),
							screenshot_url: screenshotUrl,
							cashea_screenshot_url: screenshotUrl,
							seller,
							sender_bank: isCash ? "" : String(values.sender_bank || "").trim(),
							receipt_date: values.receipt_date || todayIso,
							amount_original: values.amount_original || "",
							currency_original: values.currency_original || ((methodCurrencies[effectiveMethod] || "USD") === "Bs" ? "VES" : "USD"),
							ai_extracted: aiExtracted ? 1 : 0,
							seller_verified: verified ? 1 : 0,
						},
						freeze: true,
						freeze_message: "Registrando inicial en tienda + saldo financiado Cashea...",
						callback: (r) => {
							if (r.message && r.message.ok) {
								d.hide();
								const cnt = (r.message.allocations || []).length;
								const recTag = r.message.payment_receipt ? ` · Recibos: ${r.message.payment_receipt}` : "";
								frappe.show_alert({
									message: `Pago Cashea dividido ($${Number(r.message.initial_amount).toFixed(2)} ${effectiveMethod} + $${Number(r.message.financed_amount).toFixed(2)} Cashea) aplicado a ${cnt} nota(s)${recTag}.`,
									indicator: "green",
								});
								this.loadNotes();
							}
						},
					});
					return;
				}
				frappe.call({
					method: "cima_ve.api.delivery_notes.register_client_payment",
					args: {
						customer: client.customer,
						payment_method: values.payment_method,
						paid_amount: payAmt,
						apply_iva: values.apply_iva ? 1 : 0,
						apply_igtf: values.apply_igtf ? 1 : 0,
						reference: isCash ? "" : cleanRef,
						screenshot_url: screenshotUrl,
						seller,
						destination_bank: destBank || this.suggestDestinationBank(values.payment_method),
						sender_bank: isCash ? "" : String(values.sender_bank || "").trim(),
						receipt_date: values.receipt_date || todayIso,
						amount_original: values.amount_original || "",
						currency_original: values.currency_original || ((methodCurrencies[values.payment_method] || "USD") === "Bs" ? "VES" : "USD"),
						ai_extracted: aiExtracted ? 1 : 0,
						seller_verified: verified || isCash ? 1 : 0,
					},
					freeze: true,
					freeze_message: "Aplicando pago a Notas de Entrega más antiguas...",
					callback: (r) => {
						if (r.message && r.message.ok) {
							d.hide();
							const cnt = (r.message.allocations || []).length;
							const recTag = r.message.payment_receipt ? ` · Conciliación: ${r.message.payment_receipt}` : "";
							frappe.show_alert({
								message: `Pago de $${Number(r.message.payment_amount).toFixed(2)} aplicado a ${cnt} nota(s) de ${client.customer_name || client.customer}${recTag}.`,
								indicator: "green",
							});
							this.loadNotes();
						}
					},
				});
			},
		});

		const checkDupRef = (refVal) => {
			const clean = String(refVal || "").trim();
			if (!clean || isCashMethod(d.get_value("payment_method"))) {
				d.$wrapper.find("#ne-dup-ref-warn").html("");
				return;
			}
			frappe.call({
				method: "cima_ve.api.reconciliation.check_duplicate_reference",
				args: { reference: clean },
				callback: (r) => {
					const matches = r.message?.matches || [];
					d.$wrapper.find("#ne-dup-ref-warn").html(this.renderDuplicateWarning(matches));
				},
			});
		};

		const runCaptureAi = async (file, b64) => {
			if (!file || !b64) return;
			const statusEl = d.$wrapper.find("#ne-ai-status");
			statusEl.html(`<div class="small" style="color:#1d4ed8;font-weight:600;">✨ Leyendo capture con IA para pre-llenar banco, fecha, referencia y monto...</div>`);
			try {
				const r = await frappe.call({
					method: "cima_ve.api.reconciliation.extract_payment_capture",
					args: { file_name: file.name, file_data_base64: b64 },
				});
				const res = r.message || {};
				if (!res.ok) {
					statusEl.html(
						`<div class="small" style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:6px;padding:6px 8px;color:#475569;">✍️ ${frappe.utils.escape_html(res.message || "Completa los datos del comprobante manualmente y confirma la casilla de seguridad.")}</div>`
					);
					return;
				}
				const ex = res.extracted || {};
				aiExtracted = true;
				if (ex.receipt_date) d.set_value("receipt_date", ex.receipt_date);
				if (ex.sender_bank) d.set_value("sender_bank", ex.sender_bank);
				if (ex.destination_bank) d.set_value("destination_bank", ex.destination_bank);
				if (ex.reference) d.set_value("reference", ex.reference);
				if (ex.currency_original) d.set_value("currency_original", ex.currency_original);
				if (Number(ex.amount_original || 0) > 0) {
					origAmtManualOrAi = true;
					d.set_value("amount_original", Number(ex.amount_original));
				}
				// Force explicit seller review after AI fills fields
				d.$wrapper.find("#ne-seller-verified").prop("checked", false);
				const confMap = { high: "Alta", medium: "Media", low: "Baja — revisar con cuidado" };
				const confLabel = confMap[ex.confidence] || "Media";
				const notePart = ex.notes ? ` · ${frappe.utils.escape_html(ex.notes)}` : "";
				statusEl.html(
					`<div class="small" style="background:#ecfdf5;border:1px solid #a7f3d0;border-radius:6px;padding:6px 8px;color:#065f46;">✨ <strong>Datos leídos por IA</strong> (confianza: ${confLabel})${notePart}. Revisa cada campo y marca la casilla de confirmación abajo.</div>`
				);
				if (Array.isArray(res.duplicate_matches) && res.duplicate_matches.length) {
					d.$wrapper.find("#ne-dup-ref-warn").html(this.renderDuplicateWarning(res.duplicate_matches));
				} else if (ex.reference) {
					checkDupRef(ex.reference);
				}
			} catch (err) {
				statusEl.html(
					`<div class="small" style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:6px;padding:6px 8px;color:#475569;">✍️ No se pudo consultar la IA. Completa los datos del comprobante manualmente y confírmalos abajo.</div>`
				);
			}
		};

		const isCasheaSplitActive = () =>
			isCasheaMethod(d.get_value("payment_method")) && Boolean(d.get_value("cashea_split_enabled"));

		const getEffectiveCaptureMethod = () =>
			isCasheaSplitActive()
				? String(d.get_value("cashea_initial_method") || defaultCasheaInitialMethod).trim()
				: String(d.get_value("payment_method") || "").trim();

		const syncCasheaInitialDefault = (pct = 40) => {
			const rawPay = parseFloat(d.get_value("paid_amount"));
			const payAmt = isNaN(rawPay) ? 0 : rawPay;
			if (payAmt > 0) {
				d.set_value("cashea_initial_amount", Number((payAmt * (pct / 100)).toFixed(2)));
			}
		};

		const syncAmountOriginal = () => {
			if (origAmtManualOrAi) return;
			const baseAmt = isCasheaSplitActive()
				? parseFloat(d.get_value("cashea_initial_amount"))
				: parseFloat(d.get_value("paid_amount"));
			const payAmt = isNaN(baseAmt) ? 0 : baseAmt;
			const curr = d.get_value("currency_original") || "USD";
			if (curr === "VES" && fxRate > 0) {
				d.set_value("amount_original", Number((payAmt * fxRate).toFixed(2)));
			} else {
				d.set_value("amount_original", Number(payAmt.toFixed(2)));
			}
		};

		const toggleProofFields = () => {
			const method = d.get_value("payment_method");
			const casheaMode = isCasheaMethod(method);
			const casheaSplit = casheaMode && Boolean(d.get_value("cashea_split_enabled"));
			d.set_df_property("sb_cashea_split", "hidden", casheaMode ? 0 : 1);
			d.set_df_property("cashea_initial_method", "hidden", casheaSplit ? 0 : 1);
			d.set_df_property("cashea_initial_amount", "hidden", casheaSplit ? 0 : 1);
			d.set_df_property("cashea_order_reference", "hidden", casheaSplit ? 0 : 1);

			const effMethod = getEffectiveCaptureMethod();
			const cash = isCashMethod(effMethod);
			const requireCapture = casheaMode || !cash;
			d.set_df_property("reference", "hidden", cash ? 1 : 0);
			d.set_df_property("sender_bank", "hidden", cash ? 1 : 0);
			d.$wrapper.find("#ne-screenshot-group").show();
			d.$wrapper.find("#ne-screenshot-label").html(
				casheaSplit
					? `Capture de la Inicial / Orden Cashea <span style="color:#dc2626;font-weight:700;">* (Obligatorio — la IA pre-llena los datos de la inicial)</span>`
					: requireCapture
					? `Foto / Captura de Pantalla / Comprobante <span style="color:#dc2626;font-weight:700;">* (Obligatorio — la IA pre-llena los datos)</span>`
					: `Foto / Captura de Pantalla / Comprobante <span class="text-muted">(Opcional para efectivo)</span>`
			);
			d.$wrapper.find("#ne-verify-box").toggle(requireCapture);
			const suggested = this.suggestDestinationBank(effMethod);
			if (suggested) {
				d.set_value("destination_bank", suggested);
			}
			const curr = (methodCurrencies[effMethod] || "USD") === "Bs" ? "VES" : "USD";
			d.set_value("currency_original", curr);
			if (casheaSplit && !casheaInitManual) {
				syncCasheaInitialDefault(40);
			}
			if (!origAmtManualOrAi) syncAmountOriginal();
		};

		const updatePreview = () => {
			const rawPay = parseFloat(d.get_value("paid_amount"));
			const payAmt = isNaN(rawPay) ? 0 : rawPay;
			const method = d.get_value("payment_method") || "";
			const casheaMode = isCasheaMethod(method);
			const casheaSplit = casheaMode && Boolean(d.get_value("cashea_split_enabled"));
			const curr = methodCurrencies[method] || "USD";
			let remPay = payAmt;
			const allocRows = pendingNotes.map((n) => {
				const rem = Number(n.remaining_amount || 0);
				const alloc = remPay > 0.01 ? Math.min(remPay, rem) : 0;
				remPay = Math.max(remPay - alloc, 0);
				const statusNext = alloc >= rem - 0.01 ? "<span class='text-success'>Pagada</span>" : alloc > 0 ? "<span class='text-primary'>Pago Parcial</span>" : "<span class='text-muted'>Sin cambio</span>";
				return `<tr><td>${frappe.utils.escape_html(n.name)}</td><td>${frappe.utils.escape_html(n.posting_date || "")}</td><td class="text-right">$${rem.toFixed(2)}</td><td class="text-right"><strong>$${alloc.toFixed(2)}</strong></td><td>${statusNext}</td></tr>`;
			}).join("");
			const bsInfo = fxRate > 0 ? ` (${this.formatBs(payAmt * fxRate)})` : "";

			let casheaSplitHtml = "";
			if (casheaSplit) {
				const initAmt = Math.max(0, Number(d.get_value("cashea_initial_amount") || 0));
				const finAmt = Math.max(0, Number((payAmt - initAmt).toFixed(2)));
				const initMethod = getEffectiveCaptureMethod();
				const initBank = String(d.get_value("destination_bank") || this.suggestDestinationBank(initMethod) || initMethod);
				const pctTxt = payAmt > 0 ? `${Math.round((initAmt / payAmt) * 100)}%` : "0%";
				const finPctTxt = payAmt > 0 ? `${Math.max(0, 100 - Math.round((initAmt / payAmt) * 100))}%` : "0%";
				casheaSplitHtml = `
					<div style="background:#ecfdf5;border:1px solid #a7f3d0;border-radius:6px;padding:8px 10px;margin-top:8px;font-size:12px;color:#065f46;">
						<div style="font-weight:700;margin-bottom:3px;">✅ Conciliación exacta (2 recibos automáticos en 1 clic):</div>
						<div>1️⃣ <strong>Inicial (${pctTxt}):</strong> $${initAmt.toFixed(2)} → <strong>${frappe.utils.escape_html(initMethod)}</strong> (Cuenta: ${frappe.utils.escape_html(initBank)})</div>
						<div>2️⃣ <strong>Financiado Cashea (${finPctTxt}):</strong> $${finAmt.toFixed(2)} → <strong>Cashea</strong> (Cuenta: Cashea)</div>
					</div>
				`;
			} else if (casheaMode && payAmt > 0 && payAmt < totalPending - 0.01) {
				casheaSplitHtml = `
					<div style="background:#fffbeb;border:1px solid #f59e0b;border-radius:6px;padding:8px 10px;margin-top:8px;font-size:12px;color:#92400e;">
						<strong>⚠️ Atención Cashea:</strong> Estás aplicando solo <strong>$${payAmt.toFixed(2)}</strong> de <strong>$${totalPending.toFixed(2)}</strong>. Si solo registras la inicial (40%), la nota quedará en <strong>Pago Parcial</strong> y la comisión quedará bloqueada. Activa la división automática arriba o deja el 100% ($${totalPending.toFixed(2)}).
					</div>
				`;
			}

			d.fields_dict.totals_preview.$wrapper.html(`
				<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:10px;margin-top:6px;">
					<div><strong>Método:</strong> ${frappe.utils.escape_html(method)} <span class="label label-default">${curr}</span> · <strong>Total aplicado:</strong> $${payAmt.toFixed(2)}${bsInfo}</div>
					${casheaSplitHtml}
					<table class="table table-bordered table-condensed table-sm mt-2 mb-0" style="font-size:12px;">
						<thead><tr><th>Nota (más antigua primero)</th><th>Fecha</th><th class="text-right">Pendiente</th><th class="text-right">Se aplica</th><th>Nuevo estado</th></tr></thead>
						<tbody>${allocRows}</tbody>
					</table>
				</div>
			`);
		};

		d.fields_dict.payment_method.$input.on("change", () => {
			origAmtManualOrAi = false;
			casheaInitManual = false;
			toggleProofFields();
			updatePreview();
		});
		d.fields_dict.cashea_split_enabled.$input.on("change", () => {
			origAmtManualOrAi = false;
			toggleProofFields();
			updatePreview();
		});
		d.fields_dict.cashea_initial_method.$input.on("change", () => {
			origAmtManualOrAi = false;
			toggleProofFields();
			updatePreview();
		});
		d.fields_dict.cashea_initial_amount.$input.on("input change", () => {
			casheaInitManual = true;
			origAmtManualOrAi = false;
			syncAmountOriginal();
			updatePreview();
		});
		d.fields_dict.destination_bank.$input.on("change", () => {
			updatePreview();
		});
		d.$wrapper.on("click", ".ne-cashea-pct", (e) => {
			const pct = Number($(e.currentTarget).data("pct") || 40);
			casheaInitManual = true;
			origAmtManualOrAi = false;
			syncCasheaInitialDefault(pct);
			syncAmountOriginal();
			updatePreview();
		});
		d.fields_dict.paid_amount.$input.on("input change", () => {
			if (isCasheaSplitActive() && !casheaInitManual) {
				syncCasheaInitialDefault(40);
			}
			syncAmountOriginal();
			updatePreview();
		});
		d.fields_dict.currency_original.$input.on("change", () => {
			origAmtManualOrAi = false;
			syncAmountOriginal();
		});
		d.fields_dict.amount_original.$input.on("input", () => {
			origAmtManualOrAi = true;
		});
		d.fields_dict.reference.$input.on("input blur", () => {
			clearTimeout(dupCheckTimer);
			dupCheckTimer = setTimeout(() => checkDupRef(d.get_value("reference")), 450);
		});
		d.$wrapper.on("change", "#ne-seller-verified", () => {
			const ok = d.$wrapper.find("#ne-seller-verified").is(":checked");
			d.$wrapper.find("#ne-verify-box").css("border-color", ok ? "#16a34a" : "#f59e0b");
		});
		d.$wrapper.on("change", "#ne-payment-screenshot", async (e) => {
			const file = e.target.files && e.target.files[0];
			cachedFile = file || null;
			cachedFileB64 = "";
			aiExtracted = false;
			d.$wrapper.find("#ne-screenshot-preview").text(file ? `Archivo seleccionado: ${file.name}` : "");
			d.$wrapper.find("#ne-btn-reread-ai").toggle(Boolean(file));
			d.$wrapper.find("#ne-ai-status").html("");
			if (!file) return;
			if (file.size > 5 * 1024 * 1024) {
				frappe.msgprint("El comprobante supera el tamaño máximo permitido de 5 MB.");
				return;
			}
			try {
				cachedFileB64 = await this.readFileAsDataUrl(file);
				await runCaptureAi(file, cachedFileB64);
			} catch (err) {
				d.$wrapper.find("#ne-ai-status").html(`<div class="small text-danger">No se pudo leer el archivo seleccionado.</div>`);
			}
		});
		d.$wrapper.on("click", "#ne-btn-reread-ai", async () => {
			if (cachedFile && cachedFileB64) {
				await runCaptureAi(cachedFile, cachedFileB64);
			}
		});
		d.show();
		toggleProofFields();
		updatePreview();
		setTimeout(() => d.fields_dict.paid_amount.$input.focus().select(), 80);
	}

	openDocumentPreview({ delivery_note = "", customer = "" }) {
		const params = new URLSearchParams();
		if (delivery_note) params.set("delivery_note", delivery_note);
		if (!delivery_note && customer) params.set("customer", customer);
		const pdfUrl = `/api/method/cima_ve.api.delivery_notes.download_delivery_note_pdf?${params.toString()}`;
		const title = delivery_note ? `Nota de Entrega — ${delivery_note}` : `Estado de Cuenta — ${customer}`;
		const safeBase = (delivery_note || customer || "Cliente").replace(/[^a-zA-Z0-9_\-]+/g, "_");
		const filename = delivery_note ? `Nota_de_Entrega_${safeBase}.pdf` : `Notas_de_Entrega_${safeBase}.pdf`;

		frappe.call({
			method: "cima_ve.api.delivery_notes.get_delivery_note_document",
			args: { delivery_note, customer },
			freeze: true,
			freeze_message: "Generando documento...",
			callback: (r) => {
				if (!r.message || !r.message.html) return;
				const targetPdf = r.message.pdf_url || pdfUrl;
				if (window.CimaViewer && typeof window.CimaViewer.openDocument === "function") {
					window.CimaViewer.openDocument({
						title,
						html: r.message.html,
						pdfUrl: targetPdf,
						filename,
					});
					return;
				}
				const win = window.open("", "_blank");
				if (win && !win.closed) {
					win.document.open();
					win.document.write(r.message.html);
					win.document.close();
				}
			},
		});
	}

	openAttachProofDialog(client, preselectedDnName = "") {
		const paidNotes = (client.notes || []).filter(
			(n) => n.ve_ne_estado === "Pagada" || n.ve_ne_estado === "Pago Parcial"
		);
		if (!paidNotes.length) {
			frappe.msgprint("Este cliente no tiene Notas de Entrega pagadas o con pago parcial visibles.");
			return;
		}
		const hasProof = (n) => {
			if ((n.ve_ne_comprobante_url || "").trim()) return true;
			const hist = Array.isArray(n.payment_history) ? n.payment_history : [];
			return hist.some((h) => Boolean((h.screenshot_url || "").trim()));
		};
		const anyMissing = paidNotes.some((n) => !hasProof(n));
		const rowsHtml = paidNotes
			.map((n) => {
				const proofPresent = hasProof(n);
				const checked = preselectedDnName
					? n.name === preselectedDnName
					: anyMissing
					? !proofPresent
					: true;
				const badge = proofPresent
					? `<span class="label label-success" style="font-size:10px;">Con captura</span>`
					: `<span class="label label-warning" style="font-size:10px;">Sin captura</span>`;
				return `
					<tr>
						<td class="text-center"><input type="checkbox" data-attach-dn="${frappe.utils.escape_html(n.name)}" ${checked ? "checked" : ""} /></td>
						<td><strong>${frappe.utils.escape_html(n.name)}</strong></td>
						<td>${frappe.utils.escape_html(n.posting_date || "")}</td>
						<td class="text-right">$${Number(n.paid_amount || n.total_to_pay || n.amount || 0).toFixed(2)}</td>
						<td>${frappe.utils.escape_html(n.ve_ne_estado || "")}</td>
						<td>${badge}</td>
					</tr>
				`;
			})
			.join("");

		const destinationBanks = this.getDestinationBanks();
		const todayIso = frappe.datetime.get_today();
		const firstPaid = paidNotes[0] || {};
		let attachFile = null;
		let attachFileB64 = "";
		let attachAiExtracted = false;
		let attachDupTimer = null;

		const d = new frappe.ui.Dialog({
			title: `Adjuntar Comprobante de Pago — ${client.customer_name || client.customer}`,
			size: "large",
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "notes_picker",
					options: `
						<p class="small text-muted mb-2">Selecciona una o varias notas cubiertas por este mismo comprobante de pago (no altera inventario ni facturas).</p>
						<div class="mb-2" style="display:flex;gap:6px;">
							<button type="button" class="btn btn-xs btn-default" id="ne-attach-select-all">Seleccionar todas</button>
							<button type="button" class="btn btn-xs btn-default" id="ne-attach-select-none">Limpiar selección</button>
						</div>
						<div class="table-responsive" style="max-height:220px;overflow:auto;">
							<table class="table table-bordered table-condensed table-sm mb-0" style="font-size:12px;">
								<thead><tr><th style="width:36px;"></th><th>Nota</th><th>Fecha</th><th class="text-right">Pagado</th><th>Estado</th><th>Captura</th></tr></thead>
								<tbody>${rowsHtml}</tbody>
							</table>
						</div>
					`,
				},
				{
					fieldtype: "HTML",
					fieldname: "file_box",
					options: `
						<div class="form-group mt-2">
							<div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
								<label class="control-label small" style="margin-bottom:4px;">Foto / Captura de Pantalla / Comprobante <span style="color:#dc2626;font-weight:700;">* (La IA pre-llena los datos)</span></label>
								<button type="button" class="btn btn-xs btn-default" id="ne-attach-reread-ai" style="display:none;">✨ Releer capture con IA</button>
							</div>
							<input type="file" id="ne-attach-proof-file" class="form-control input-sm" accept="image/*,.pdf" />
							<div id="ne-attach-proof-preview" class="small text-muted mt-1"></div>
							<div id="ne-attach-ai-status" class="mt-1"></div>
						</div>
					`,
				},
				{
					label: "Banco / Cuenta Receptora (donde cayó el dinero)",
					fieldname: "destination_bank",
					fieldtype: "Select",
					options: ["", ...destinationBanks].join("\n"),
					default: this.suggestDestinationBank(firstPaid.ve_ne_metodo_pago || ""),
				},
				{
					label: "Fecha real del pago (Capture)",
					fieldname: "receipt_date",
					fieldtype: "Date",
					default: todayIso,
				},
				{
					label: "Banco Emisor",
					fieldname: "sender_bank",
					fieldtype: "Data",
				},
				{
					fieldtype: "Column Break",
					fieldname: "cb_attach_1",
				},
				{
					label: "Número de Referencia Exacto",
					fieldname: "reference",
					fieldtype: "Data",
					description: "Se guardará en las notas seleccionadas y en Conciliación Bancaria.",
				},
				{
					label: "Monto exacto del capture",
					fieldname: "amount_original",
					fieldtype: "Float",
				},
				{
					label: "Moneda del capture",
					fieldname: "currency_original",
					fieldtype: "Select",
					options: "VES\nUSD",
					default: "USD",
				},
				{
					fieldtype: "Section Break",
					fieldname: "sb_attach_verify",
				},
				{
					fieldtype: "HTML",
					fieldname: "attach_verify_box",
					options: `
						<div id="ne-attach-dup-warn"></div>
						<div id="ne-attach-verify-box" style="background:#fffbeb;border:2px solid #f59e0b;border-radius:10px;padding:10px 12px;margin-top:4px;">
							<label style="display:flex;align-items:flex-start;gap:8px;cursor:pointer;margin:0;font-weight:700;color:#92400e;font-size:12.5px;">
								<input type="checkbox" id="ne-attach-verified" style="margin-top:2px;transform:scale(1.15);" />
								<span>Confirmo que revisé y verifiqué banco receptor, fecha real del pago, referencia exacta y monto contra el capture adjunto.</span>
							</label>
						</div>
					`,
				},
				{
					label: "Enviar comprobante al grupo de WhatsApp Capture de pagos",
					fieldname: "notify_whatsapp",
					fieldtype: "Check",
					default: 1,
				},
			],
			primary_action_label: "Guardar Comprobante",
			primary_action: async (values) => {
				const selected = d.$wrapper
					.find("[data-attach-dn]:checked")
					.toArray()
					.map((el) => $(el).attr("data-attach-dn"))
					.filter(Boolean);
				if (!selected.length) {
					frappe.msgprint("Selecciona al menos una Nota de Entrega.");
					return;
				}
				const fileInput = d.$wrapper.find("#ne-attach-proof-file")[0];
				const file = (fileInput && fileInput.files && fileInput.files[0]) || attachFile;
				if (!file) {
					frappe.msgprint("Selecciona la foto o PDF del comprobante de pago.");
					return;
				}
				if (file.size > 5 * 1024 * 1024) {
					frappe.msgprint("El comprobante supera el tamaño máximo permitido de 5 MB.");
					return;
				}
				if (!String(values.destination_bank || "").trim()) {
					frappe.msgprint("Selecciona el Banco / Cuenta Receptora donde ingresó el pago.");
					return;
				}
				if (!d.$wrapper.find("#ne-attach-verified").is(":checked")) {
					frappe.msgprint("Debes confirmar la casilla de seguridad verificando que banco, fecha, referencia y monto coinciden con el capture.");
					d.$wrapper.find("#ne-attach-verify-box").css("border-color", "#dc2626");
					return;
				}
				try {
					const b64 = attachFileB64 && attachFile === file ? attachFileB64 : await this.readFileAsDataUrl(file);
					frappe.call({
						method: "cima_ve.api.delivery_notes.attach_payment_proof_to_delivery_notes",
						args: {
							delivery_notes: JSON.stringify(selected),
							file_name: file.name,
							file_data_base64: b64,
							reference: values.reference || "",
							notify_whatsapp: values.notify_whatsapp ? 1 : 0,
							destination_bank: values.destination_bank || "",
							sender_bank: values.sender_bank || "",
							receipt_date: values.receipt_date || todayIso,
							amount_original: values.amount_original || "",
							currency_original: values.currency_original || "",
							ai_extracted: attachAiExtracted ? 1 : 0,
							seller_verified: 1,
						},
						freeze: true,
						freeze_message: "Subiendo comprobante y vinculando a las notas...",
						callback: (r) => {
							if (r.message && r.message.ok) {
								d.hide();
								const recTag = r.message.payment_receipt ? ` · Conciliación: ${r.message.payment_receipt}` : "";
								frappe.show_alert({
									message: `Comprobante adjuntado a ${selected.length} nota(s) de entrega${recTag}.`,
									indicator: "green",
								});
								this.loadNotes();
							}
						},
					});
				} catch (err) {
					frappe.msgprint("No se pudo leer el archivo seleccionado.");
				}
			},
		});

		const checkAttachDup = (refVal) => {
			const clean = String(refVal || "").trim();
			if (!clean) {
				d.$wrapper.find("#ne-attach-dup-warn").html("");
				return;
			}
			frappe.call({
				method: "cima_ve.api.reconciliation.check_duplicate_reference",
				args: { reference: clean },
				callback: (r) => {
					d.$wrapper.find("#ne-attach-dup-warn").html(this.renderDuplicateWarning(r.message?.matches || []));
				},
			});
		};

		const runAttachAi = async (file, b64) => {
			if (!file || !b64) return;
			const st = d.$wrapper.find("#ne-attach-ai-status");
			st.html(`<div class="small" style="color:#1d4ed8;font-weight:600;">✨ Leyendo capture con IA...</div>`);
			try {
				const r = await frappe.call({
					method: "cima_ve.api.reconciliation.extract_payment_capture",
					args: { file_name: file.name, file_data_base64: b64 },
				});
				const res = r.message || {};
				if (!res.ok) {
					st.html(`<div class="small" style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:6px;padding:6px 8px;color:#475569;">✍️ ${frappe.utils.escape_html(res.message || "Completa los datos manualmente.")}</div>`);
					return;
				}
				const ex = res.extracted || {};
				attachAiExtracted = true;
				if (ex.receipt_date) d.set_value("receipt_date", ex.receipt_date);
				if (ex.sender_bank) d.set_value("sender_bank", ex.sender_bank);
				if (ex.destination_bank) d.set_value("destination_bank", ex.destination_bank);
				if (ex.reference) d.set_value("reference", ex.reference);
				if (ex.currency_original) d.set_value("currency_original", ex.currency_original);
				if (Number(ex.amount_original || 0) > 0) d.set_value("amount_original", Number(ex.amount_original));
				d.$wrapper.find("#ne-attach-verified").prop("checked", false);
				st.html(`<div class="small" style="background:#ecfdf5;border:1px solid #a7f3d0;border-radius:6px;padding:6px 8px;color:#065f46;">✨ <strong>Datos leídos por IA.</strong> Revísalos contra el comprobante y marca la confirmación abajo.</div>`);
				if (Array.isArray(res.duplicate_matches) && res.duplicate_matches.length) {
					d.$wrapper.find("#ne-attach-dup-warn").html(this.renderDuplicateWarning(res.duplicate_matches));
				} else if (ex.reference) {
					checkAttachDup(ex.reference);
				}
			} catch (err) {
				st.html(`<div class="small text-muted">✍️ Completa los datos del comprobante manualmente y confírmalos abajo.</div>`);
			}
		};

		d.show();
		d.$wrapper.on("click", "#ne-attach-select-all", () => d.$wrapper.find("[data-attach-dn]").prop("checked", true));
		d.$wrapper.on("click", "#ne-attach-select-none", () => d.$wrapper.find("[data-attach-dn]").prop("checked", false));
		d.fields_dict.reference.$input.on("input blur", () => {
			clearTimeout(attachDupTimer);
			attachDupTimer = setTimeout(() => checkAttachDup(d.get_value("reference")), 450);
		});
		d.$wrapper.on("change", "#ne-attach-verified", () => {
			const ok = d.$wrapper.find("#ne-attach-verified").is(":checked");
			d.$wrapper.find("#ne-attach-verify-box").css("border-color", ok ? "#16a34a" : "#f59e0b");
		});
		d.$wrapper.on("change", "#ne-attach-proof-file", async (e) => {
			const file = e.target.files && e.target.files[0];
			attachFile = file || null;
			attachFileB64 = "";
			attachAiExtracted = false;
			d.$wrapper.find("#ne-attach-proof-preview").text(file ? `Archivo seleccionado: ${file.name}` : "");
			d.$wrapper.find("#ne-attach-reread-ai").toggle(Boolean(file));
			d.$wrapper.find("#ne-attach-ai-status").html("");
			if (!file) return;
			if (file.size > 5 * 1024 * 1024) {
				frappe.msgprint("El comprobante supera el tamaño máximo permitido de 5 MB.");
				return;
			}
			try {
				attachFileB64 = await this.readFileAsDataUrl(file);
				await runAttachAi(file, attachFileB64);
			} catch (err) {
				d.$wrapper.find("#ne-attach-ai-status").html(`<div class="small text-danger">No se pudo leer el archivo seleccionado.</div>`);
			}
		});
		d.$wrapper.on("click", "#ne-attach-reread-ai", async () => {
			if (attachFile && attachFileB64) {
				await runAttachAi(attachFile, attachFileB64);
			}
		});
	}

	openWarrantyDialog(note) {
		const items = Array.isArray(note.items) ? note.items : [];
		if (!items.length) {
			frappe.msgprint("No se encontraron productos en esta Nota de Entrega.");
			return;
		}
		const itemOptions = items.map((it) => ({
			value: it.item_code,
			label: `${it.item_name || it.item_code} (${it.item_code}) — Despachado: ${Number(it.qty || 0)}`,
		}));
		const d = new frappe.ui.Dialog({
			title: `🔁 Cambio por Garantía — ${note.name}`,
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "info",
					options: `
						<div class="mb-2" style="background:#f0fdfa;border:1px solid #99f6e4;color:#115e59;border-radius:8px;padding:9px 11px;font-size:12px;">
							<strong>Cliente:</strong> ${frappe.utils.escape_html(note.customer_name || note.customer || "")} · <strong>Nota:</strong> ${frappe.utils.escape_html(note.name)}<br>
							Descuenta el equipo bueno de reemplazo del <strong>Almacén Principal</strong> e ingresa el dañado en <strong>Garantías / Defectuosos</strong>. <u>NO altera pagos, facturas ni comisiones del vendedor.</u>
						</div>
					`,
				},
				{
					label: "Producto devuelto (dañado)",
					fieldname: "item_code",
					fieldtype: "Select",
					options: itemOptions,
					default: itemOptions[0].value,
					reqd: 1,
				},
				{
					label: "Cantidad a cambiar",
					fieldname: "qty",
					fieldtype: "Float",
					default: 1,
					reqd: 1,
				},
				{
					label: "Tipo de cambio",
					fieldname: "exchange_mode",
					fieldtype: "Select",
					options: "Mismo modelo (Cambio 1 a 1)\nOtro modelo (Producto distinto)",
					default: "Mismo modelo (Cambio 1 a 1)",
					reqd: 1,
				},
				{
					label: "Producto de reemplazo (solo si es otro modelo)",
					fieldname: "replacement_item_code",
					fieldtype: "Link",
					options: "Item",
					hidden: 1,
				},
				{
					label: "Motivo / Falla reportada",
					fieldname: "reason",
					fieldtype: "Small Text",
					reqd: 1,
					description: "Ej: No carga, puerto USB flojo, falla de fábrica...",
				},
			],
			primary_action_label: "Confirmar Cambio por Garantía",
			primary_action: (values) => {
				const qtyVal = Number(values.qty || 0);
				if (isNaN(qtyVal) || qtyVal <= 0) {
					frappe.msgprint("Ingresa una cantidad válida mayor a 0.");
					return;
				}
				const isOtherModel = String(values.exchange_mode || "").startsWith("Otro modelo");
				const replCode = isOtherModel ? String(values.replacement_item_code || "").trim() : "";
				if (isOtherModel && !replCode) {
					frappe.msgprint("Selecciona el producto de reemplazo.");
					return;
				}
				if (String(values.reason || "").trim().length < 3) {
					frappe.msgprint("Indica el motivo o falla reportada (mínimo 3 caracteres).");
					return;
				}
				frappe.call({
					method: "cima_ve.api.delivery_notes.register_warranty_exchange",
					args: {
						delivery_note: note.name,
						item_code: values.item_code,
						qty: qtyVal,
						reason: values.reason,
						replacement_item_code: replCode,
					},
					freeze: true,
					freeze_message: "Registrando cambio por garantía en inventario...",
					callback: (r) => {
						if (r.message && r.message.ok) {
							d.hide();
							const stes = (r.message.stock_entries || []).join(", ");
							frappe.show_alert({
								message: `Garantía registrada (${stes}). Unidad dañada ingresada en ${r.message.warranty_warehouse}.`,
								indicator: "green",
							});
							if (r.message.html) {
								if (window.CimaViewer && typeof window.CimaViewer.openDocument === "function") {
									window.CimaViewer.openDocument({
										title: `Comprobante de Garantía — ${note.name}`,
										html: r.message.html,
									});
								} else {
									frappe.msgprint({
										title: "Comprobante de Garantía Listo",
										message: `<p>Cambio registrado correctamente (<strong>${frappe.utils.escape_html(stes)}</strong>).</p><div style="max-height:420px;overflow:auto;border:1px solid #cbd5e1;border-radius:8px;padding:8px;">${r.message.html}</div>`,
										wide: true,
									});
								}
							}
							this.loadNotes();
						}
					},
				});
			},
		});

		const syncMode = () => {
			const isOther = String(d.get_value("exchange_mode") || "").startsWith("Otro modelo");
			d.set_df_property("replacement_item_code", "hidden", isOther ? 0 : 1);
			d.set_df_property("replacement_item_code", "reqd", isOther ? 1 : 0);
		};
		d.show();
		d.fields_dict.exchange_mode.$input.on("change", syncMode);
		syncMode();
	}

	openShareSellersDialog(note) {
		const cfg = this.data?.config || {};
		const sellerPool = (Array.isArray(cfg.all_sellers) && cfg.all_sellers.length)
			? cfg.all_sellers
			: (cfg.sellers || []);
		const sellerOpts = sellerPool.map((s) => ({
			label: `${s.fullname || s.user} (${s.user})`,
			value: s.user,
		}));
		if (note.seller_user && !sellerOpts.some((o) => o.value === note.seller_user)) {
			sellerOpts.unshift({
				label: `${note.seller_name || note.seller_user} (${note.seller_user})`,
				value: note.seller_user,
			});
		}
		const coSellerOpts = [
			{ label: "-- Sin compartir (100% Vendedor Principal) --", value: "" },
			...sellerOpts,
		];

		const d = new frappe.ui.Dialog({
			title: `🤝 Compartir Venta — ${note.name}`,
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "info_html",
					options: `
						<div class="alert alert-info" style="margin-bottom:10px;">
							<div><strong>Cliente:</strong> ${frappe.utils.escape_html(note.customer_name || note.customer || "")}</div>
							<div><strong>Total Nota:</strong> $${Number(note.total_to_pay || note.amount || 0).toFixed(2)} · <strong>Comisión Total:</strong> $${Number(note.commission_amount || 0).toFixed(2)}</div>
							<div class="small mt-1">Al seleccionar un segundo vendedor, la comisión y la venta se reparten automáticamente en <strong>Comisiones Semanales</strong> y ambos vendedores verán la nota.</div>
						</div>
					`,
				},
				{
					label: "Vendedor Principal",
					fieldname: "seller_user",
					fieldtype: "Select",
					reqd: 1,
					options: sellerOpts,
					default: note.seller_user || "",
				},
				{
					label: "Segundo Vendedor (Venta Compartida)",
					fieldname: "co_seller_user",
					fieldtype: "Select",
					options: coSellerOpts,
					default: note.co_seller_user || "",
				},
				{
					label: "% para Vendedor Principal",
					fieldname: "primary_seller_pct",
					fieldtype: "Float",
					default: note.is_shared_sale ? Number(note.seller_share_pct || 50) : 50,
					description: "Ej: 50 para 50% / 50%. El segundo vendedor recibe automáticamente el resto (100% - este valor).",
				},
			],
			primary_action_label: "Guardar Reparto",
			primary_action: (values) => {
				const primary = (values.seller_user || "").trim();
				const co = (values.co_seller_user || "").trim();
				const pct = Number(values.primary_seller_pct || 50);
				if (co && co.toLowerCase() === primary.toLowerCase()) {
					frappe.msgprint("El segundo vendedor debe ser distinto al vendedor principal.");
					return;
				}
				if (co && (isNaN(pct) || pct < 1 || pct > 99)) {
					frappe.msgprint("El porcentaje para una venta compartida debe estar entre 1% y 99%.");
					return;
				}
				frappe.call({
					method: "cima_ve.api.delivery_notes.update_delivery_note_sellers",
					args: {
						delivery_note: note.name,
						seller_user: primary,
						co_seller_user: co,
						primary_seller_pct: co ? pct : 100,
					},
					freeze: true,
					freeze_message: "Guardando reparto de vendedores...",
					callback: (r) => {
						if (r.message && r.message.ok) {
							d.hide();
							const msg = r.message.is_shared_sale
								? `Venta compartida guardada: ${r.message.seller_name} (${r.message.seller_share_pct}%) + ${r.message.co_seller_name} (${r.message.co_seller_share_pct}%)`
								: `Vendedor actualizado: ${r.message.seller_name} (100%)`;
							frappe.show_alert({ message: msg, indicator: "green" });
							this.loadNotes();
						}
					},
				});
			},
		});

		const syncPctField = () => {
			const hasCo = Boolean((d.get_value("co_seller_user") || "").trim());
			d.set_df_property("primary_seller_pct", "hidden", hasCo ? 0 : 1);
		};
		d.show();
		d.fields_dict.co_seller_user.$input.on("change", syncPctField);
		syncPctField();
	}

	openUndoPaymentDialog(note) {
		const d = new frappe.ui.Dialog({
			title: `Deshacer Pago — ${note.name}`,
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "warn",
					options: `<p>Al deshacer el pago de <strong>${frappe.utils.escape_html(note.name)}</strong>, se anularán únicamente los pagos y la factura (<strong>${frappe.utils.escape_html(note.ve_ne_factura || "asociada")}</strong>) y la Nota de Entrega volverá a estado <strong>Pendiente</strong>.</p><p class="text-muted small"><strong>La Nota de Entrega y sus productos NO se eliminan ni se devuelve inventario</strong>; podrás volver a registrar el pago correctamente enseguida.</p>`,
				},
				{
					label: "Motivo (Opcional)",
					fieldname: "reason",
					fieldtype: "Small Text",
				},
			],
			primary_action_label: "Confirmar — Volver a Pendiente",
			primary_action: (values) => {
				frappe.call({
					method: "cima_ve.api.delivery_notes.undo_delivery_note_payment",
					args: {
						delivery_note: note.name,
						reason: values.reason || "",
					},
					freeze: true,
					freeze_message: "Anulando pago y devolviendo nota a Pendiente...",
					callback: (r) => {
						if (r.message && r.message.ok) {
							d.hide();
							frappe.show_alert({
								message: `Pago deshecho. ${note.name} volvió a estado Pendiente.`,
								indicator: "orange",
							});
							this.loadNotes();
						}
					},
				});
			},
		});
		d.show();
	}

	openRevertDialog(note) {
		const hasPayments = Boolean(note.ve_ne_factura) || Number(note.paid_amount || 0) > 0;
		const accountingNote =
			"La reversión cancela los movimientos contables en ERPNext; no ejecuta una transferencia bancaria de reembolso.";
		const detailsMsg = hasPayments
			? `Al revertir <strong>${frappe.utils.escape_html(note.name)}</strong>, se devolverán los productos al inventario y se anularán automáticamente la factura (<strong>${frappe.utils.escape_html(note.ve_ne_factura || "asociada")}</strong>) y los pagos registrados. El registro se conservará en el historial como <strong>Cancelada</strong>.`
			: `Al revertir <strong>${frappe.utils.escape_html(note.name)}</strong>, todos los productos serán devueltos al inventario automáticamente y el registro se conservará en el historial como <strong>Cancelada</strong>.`;
		const d = new frappe.ui.Dialog({
			title: `Revertir Nota de Entrega — ${note.name}`,
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "warn",
					options: `<p>${detailsMsg}</p><p class="text-muted small">${accountingNote}</p>`,
				},
				{
					label: "Motivo de Reversión (Opcional)",
					fieldname: "reason",
					fieldtype: "Small Text",
				},
			],
			primary_action_label: "Confirmar Reversión",
			primary_action: (values) => {
				frappe.call({
					method: "cima_ve.api.delivery_notes.revert_delivery_note",
					args: {
						delivery_note: note.name,
						reason: values.reason || "",
					},
					freeze: true,
					freeze_message: "Revirtiendo Nota de Entrega, pagos e inventario...",
					callback: (r) => {
						if (r.message && r.message.ok) {
							d.hide();
							frappe.show_alert({
								message: `Nota ${note.name} revertida y marcada como Cancelada.`,
								indicator: "orange",
							});
							this.loadNotes();
						}
					},
				});
			},
		});
		d.show();
	}

	openCommissionCalculator() {
		frappe.call({
			method: "cima_ve.api.delivery_notes.calculate_seller_commissions",
			args: {
				...this.filters,
				persist_missing: 1,
			},
			freeze: true,
			freeze_message: "Calculando comisiones de vendedores...",
			callback: (r) => {
				if (!r.message) return;
				const res = r.message;
				const bySeller = res.by_seller || [];
				if (res.persisted_count > 0) {
					this.loadNotes();
				}

				const sellerFilterLabel = this.filters.seller
					? frappe.utils.escape_html(this.wrapper.find("#ne-filter-seller option:selected").text() || this.filters.seller)
					: "Todos los vendedores";
				const dateRangeLabel =
					this.filters.from_date || this.filters.to_date
						? `${this.filters.from_date || "..."} → ${this.filters.to_date || "..."}`
						: "Todas las fechas";
				const statusLabel = this.filters.status || "Todos los estados";

				const rowsHtml = bySeller.length
					? bySeller
							.map(
								(b) => `
						<tr>
							<td><strong>${frappe.utils.escape_html(b.seller_name || b.seller_user)}</strong><div class="text-muted small">${frappe.utils.escape_html(b.seller_user)}</div></td>
							<td class="text-center">${b.notes_count} <div class="text-muted small">(${b.paid_notes_count} pag. / ${b.pending_notes_count} pend.)</div></td>
							<td class="text-right">$${Number(b.sales_total || 0).toFixed(2)}</td>
							<td class="text-right">$${Number(b.cost_total || 0).toFixed(2)}</td>
							<td class="text-right">$${Number(b.margin_total || 0).toFixed(2)}</td>
							<td class="text-right text-success">$${Number(b.commission_usd || 0).toFixed(2)}</td>
							<td class="text-right text-primary"><strong>${this.formatBs(b.commission_bs || 0)}</strong><div class="text-muted small">(equiv. $${Number(b.commission_bs_usd_equiv || 0).toFixed(2)})</div></td>
							<td class="text-right text-warning">$${Number(b.pending_commission || 0).toFixed(2)}</td>
							<td class="text-right" style="font-weight:700;color:#5b21b6;">$${Number(b.commission_total || 0).toFixed(2)}</td>
						</tr>`
							)
							.join("")
					: `<tr><td colspan="8" class="text-center text-muted p-3">No hay notas activas con comisión para los filtros seleccionados.</td></tr>`;

				const d = new frappe.ui.Dialog({
					title: "Cálculo de Comisiones por Vendedor",
					size: "large",
					fields: [
						{
							fieldtype: "HTML",
							fieldname: "commission_report",
							options: `
								<div class="mb-3 p-2 small" style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;">
									<strong>Filtros aplicados:</strong> ${sellerFilterLabel} · ${frappe.utils.escape_html(statusLabel)} · ${frappe.utils.escape_html(dateRangeLabel)}
									${res.persisted_count > 0 ? `<span class="label label-info ml-2">${res.persisted_count} notas históricas actualizadas</span>` : ""}
								</div>
								<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin-bottom:14px;">
									<div style="background:#fff;border:1px solid #e2e8f0;border-radius:6px;padding:10px;">
										<div class="small text-muted">Ventas Netas</div>
										<div style="font-size:16px;font-weight:700;">$${Number(res.total_sales || 0).toFixed(2)}</div>
									</div>
									<div style="background:#fff;border:1px solid #e2e8f0;border-radius:6px;padding:10px;">
										<div class="small text-muted">Costo Productos</div>
										<div style="font-size:16px;font-weight:700;">$${Number(res.total_cost || 0).toFixed(2)}</div>
									</div>
									<div style="background:#fff;border:1px solid #e2e8f0;border-radius:6px;padding:10px;">
										<div class="small text-muted">Margen de Ganancia</div>
										<div style="font-size:16px;font-weight:700;color:#0f766e;">$${Number(res.total_margin || 0).toFixed(2)}</div>
									</div>
									<div style="background:#f5f3ff;border:1px solid #ddd6fe;border-radius:6px;padding:10px;">
										<div class="small" style="color:#5b21b6;">Total Comisión a Pagar</div>
										<div style="font-size:18px;font-weight:800;color:#5b21b6;">$${Number(res.total_commission || 0).toFixed(2)}</div>
										<div class="small text-muted">Pagadas: $${Number(res.paid_commission || 0).toFixed(2)} · Pend: $${Number(res.pending_commission || 0).toFixed(2)}</div>
									</div>
								</div>
								<div class="table-responsive">
									<table class="table table-bordered table-sm">
										<thead>
											<tr>
												<th>Vendedor</th>
												<th class="text-center">Notas</th>
												<th class="text-right">Ventas Netas</th>
												<th class="text-right">Costo</th>
												<th class="text-right">Margen</th>
												<th class="text-right">A Pagar en $</th>
												<th class="text-right">A Pagar en Bs</th>
												<th class="text-right">Com. Pendientes</th>
												<th class="text-right">Total Comisión ($)</th>
											</tr>
										</thead>
										<tbody>${rowsHtml}</tbody>
									</table>
								</div>
							`,
						},
					],
					primary_action_label: "Cerrar",
					primary_action: () => d.hide(),
				});
				d.show();
			},
		});
	}

	openCreditReminderDialog(dnName) {
		frappe.call({
			method: "cima_ve.api.delivery_notes.get_credit_due_reminder_preview",
			args: { delivery_note: dnName },
			freeze: true,
			freeze_message: "Preparando recordatorio de pago...",
			callback: (r) => {
				const info = r.message;
				if (!info) return;
				const sentKeys = Object.keys(info.sent_log || {});
				const sentHistoryHtml = sentKeys.length
					? `<div class="small text-muted mt-2"><strong>Historial enviado:</strong> ${sentKeys
							.map((k) => {
								const entry = info.sent_log[k] || {};
								const ch = [entry.whatsapp_sent ? "WA" : "", entry.email_sent ? "Email" : ""].filter(Boolean).join("+") || "OK";
								return `<span class="label label-default" style="margin-right:4px;">${frappe.utils.escape_html(k)} (${frappe.utils.escape_html(ch)})</span>`;
							})
							.join("")}</div>`
					: `<div class="small text-muted mt-2">Aún no se han enviado recordatorios para esta nota.</div>`;

				const d = new frappe.ui.Dialog({
					title: `🔔 Recordatorio de Pago — ${info.customer_name} (${dnName})`,
					size: "large",
					fields: [
						{
							fieldtype: "HTML",
							fieldname: "meta_banner",
							options: `
								<div style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;padding:10px 12px;margin-bottom:10px;font-size:12.5px;">
									<div><strong>Estado vencimiento:</strong> ${frappe.utils.escape_html(info.milestone_label || "")} · <strong>Vence:</strong> ${frappe.utils.escape_html(info.due_date || "Sin fecha")} · <strong>Saldo pendiente:</strong> $${Number(info.remaining_usd || 0).toFixed(2)}</div>
									<div class="small text-muted mt-1">Recordatorios automáticos activos todos los días a las 9:00 AM en los hitos: <strong>-5, -2, -1, 0, +3 y +5 días</strong> respecto al vencimiento.</div>
									${sentHistoryHtml}
								</div>
							`,
						},
						{
							label: "Teléfono WhatsApp del Cliente (ej. +584141234567)",
							fieldname: "customer_phone",
							fieldtype: "Data",
							default: info.client_phone || "",
						},
						{
							label: "Correo Electrónico del Cliente",
							fieldname: "customer_email",
							fieldtype: "Data",
							default: info.client_email || "",
						},
						{
							label: "Enviar por WhatsApp (automático vía Webhook)",
							fieldname: "send_whatsapp",
							fieldtype: "Check",
							default: info.webhook_configured ? 1 : 0,
						},
						{
							label: "Enviar por Correo Electrónico (con PDF adjunto)",
							fieldname: "send_email",
							fieldtype: "Check",
							default: 1,
						},
						{
							fieldtype: "HTML",
							fieldname: "msg_preview",
							options: `
								<div class="mt-2">
									<label class="control-label small">Vista previa del mensaje</label>
									<pre style="white-space:pre-wrap;font-family:inherit;font-size:12px;background:#f0fdf4;border:1px solid #bbf7d0;border-radius:8px;padding:10px;max-height:230px;overflow:auto;margin-bottom:0;">${frappe.utils.escape_html(info.whatsapp_text || "")}</pre>
								</div>
							`,
						},
					],
					primary_action_label: "🔔 Enviar Recordatorio Ahora",
					primary_action: (vals) => {
						if (!vals.send_email && !vals.send_whatsapp) {
							frappe.msgprint("Selecciona al menos un canal (WhatsApp o Correo) para enviar.");
							return;
						}
						frappe.call({
							method: "cima_ve.api.delivery_notes.send_credit_due_reminder_manual",
							args: {
								delivery_note: dnName,
								customer_phone: vals.customer_phone || "",
								customer_email: vals.customer_email || "",
								send_email: vals.send_email ? 1 : 0,
								send_whatsapp: vals.send_whatsapp ? 1 : 0,
							},
							freeze: true,
							freeze_message: "Enviando recordatorio al cliente...",
							callback: (res) => {
								const out = res.message || {};
								const summary = [
									out.whatsapp_sent ? "✅ WhatsApp enviado" : (vals.send_whatsapp ? "⚠️ WhatsApp no enviado (verifica teléfono/webhook)" : ""),
									out.email_sent ? "✅ Correo enviado con PDF" : (vals.send_email ? "⚠️ Correo no enviado (verifica email)" : ""),
								]
									.filter(Boolean)
									.join(" · ");
								frappe.show_alert({ message: summary || "Proceso completado.", indicator: (out.whatsapp_sent || out.email_sent) ? "green" : "orange" });
								d.hide();
							},
						});
					},
					secondary_action_label: "📲 Abrir en WhatsApp",
					secondary_action: () => {
						const rawPhone = String(d.get_value("customer_phone") || info.client_phone || "").replace(/\D+/g, "");
						const normDigits = rawPhone.length === 11 && rawPhone.startsWith("0") ? "58" + rawPhone.slice(1) : rawPhone;
						if (!normDigits) {
							frappe.msgprint("Ingresa primero el número de WhatsApp del cliente.");
							return;
						}
						const waUrl = `https://wa.me/${normDigits}?text=${encodeURIComponent(info.whatsapp_text || "")}`;
						window.open(waUrl, "_blank", "noopener");
					},
				});
				d.show();
			},
		});
	}
}
