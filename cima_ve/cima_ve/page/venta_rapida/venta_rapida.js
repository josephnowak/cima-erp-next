frappe.pages["venta-rapida"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: "Facturación Rápida",
		single_column: true,
	});

	wrapper.cimaSellerPortal = new CimaSellerPortal(page, wrapper);
};

frappe.pages["venta-rapida"].on_page_show = function (wrapper) {
	const draft = frappe.cimaClientPackageDraft;
	if (!draft || !wrapper.cimaSellerPortal) return;
	delete frappe.cimaClientPackageDraft;
	wrapper.cimaSellerPortal.offerClientPackageDraft(draft);
};

class CimaSellerPortal {
	constructor(page, wrapper) {
		this.page = page;
		this.wrapper = $(wrapper);
		this.state = {
			activeTab: "facturar",
			bootstrap: {
				price_lists: [],
				warehouses: [],
				sales_channels: [],
				sales_persons: [],
				seller_options: [],
				co_seller_options: [],
				default_price_list: "",
				default_warehouse: "",
				default_sales_channel: "Detal",
				default_sales_person: "",
				auto_discount_enabled: true,
				auto_discount_tiers: [],
			},
			priceList: "",
			warehouse: "",
			salesChannel: "Detal",
			commissionOption: "",
			selectedSellerUser: "",
			selectedSalesPerson: "",
			sharedSaleEnabled: false,
			coSellerUser: "",
			primarySellerPct: 50,
			dueDate: "",
			selectedCustomer: null,
			applyAutoDiscount: true,
			manualDiscountEnabled: false,
			manualDiscountPct: 0,
			cart: [],
			inventoryItems: [],
			quotations: [],
			lastInvoiceResult: null,
			lastQuotationResult: null,
			clientPackageDraft: false,
			servicePartsEnabled: false,
			serviceInternalParts: [],
			servicePartSearchResults: [],
			serviceExternalCost: 0,
			serviceExternalDetail: "",
			isPreventaVip: false,
			vipEligibility: null,
			vipExceptionNote: "",
		};
		this._pricingSeq = 0;
		this._pricingTimer = null;
		this._servicePartTimer = null;
		this._customerSeq = 0;
		this._vipEligSeq = 0;
		this._inventoryReady = false;
		this._inventoryRequest = null;
		this._inventoryCache = null;

		this.renderShell();
		this.bindEvents();
		this.syncAdminVisibility();
		this.loadBootstrap();
		this.loadCustomers("");
	}

	offerClientPackageDraft(draft) {
		if (!this._inventoryReady) {
			this.pendingClientPackageDraft = draft;
			return;
		}
		if (!this.isAdmin() || !draft.items?.length) return;
		const apply = () => {
			clearTimeout(this._pricingTimer);
			this._pricingSeq += 1;
			this.state.clientPackageDraft = true;
			this.state.selectedCustomer = draft.customer;
			this.state.cart = draft.items.map((row) => ({
				item_code: row.item_code, item_name: row.item_name, qty: Number(row.qty), rate: 0,
			}));
			this.state.priceList = draft.price_list;
			this.state.warehouse = draft.warehouse;
			this.state.dueDate = "";
			this.state.manualDiscountEnabled = false;
			this.state.manualDiscountPct = 0;
			this.wrapper.find("#cima-price-list, #cima-inv-price-list").val(draft.price_list);
			this.wrapper.find("#cima-warehouse, #cima-inv-warehouse").val(draft.warehouse);
			this.wrapper.find("#cima-customer-search").val(draft.customer_name || draft.customer);
			this.wrapper.find("#cima-due-date, #cima-customer-email").val("");
			this.wrapper.find("#cima-enable-discount").prop("checked", false);
			this.wrapper.find("#cima-discount-pct").val("0");
			this.wrapper.find("#cima-manual-discount-box").hide();
			this.switchTab("facturar");
			this.loadCustomers(draft.customer);
			this.loadInventory();
			this.renderCart();
			this.refreshCartPricing();
			this.wrapper.find("#cima-result-area").html('<div class="alert alert-info">Paquete editable. Revisa los precios y cantidades actuales antes de confirmar; aún no se ha emitido ninguna nota.</div>');
		};
		if (this.state.cart.length) frappe.confirm("¿Reemplazar el carrito actual por el paquete sugerido?", apply);
		else apply();
	}

	isAdmin() {
		return Boolean(
			(this.state.bootstrap && this.state.bootstrap.is_admin) ||
			(frappe.user && frappe.user.has_role && frappe.user.has_role("System Manager"))
		);
	}

	canSelectSeller() {
		return Boolean(
			this.isAdmin() ||
			(this.state.bootstrap && this.state.bootstrap.can_select_seller)
		);
	}

	requiresSellerSelection() {
		return Boolean(this.state.bootstrap && this.state.bootstrap.require_seller_selection);
	}

	updateEmitButtonState() {
		const missingSeller = this.requiresSellerSelection() && !this.state.selectedSellerUser;
		this.wrapper.find("#cima-btn-emit").prop(
			"disabled",
			!this.state.selectedCustomer || !this.state.cart.length || !this.state.dueDate || missingSeller
		);
		this.wrapper.find("#cima-btn-quote").prop(
			"disabled",
			!this.state.selectedCustomer || !this.state.cart.length || missingSeller
		);
	}

	syncAdminVisibility() {
		this.wrapper.find("[data-admin-only='1']").toggle(this.isAdmin());
	}

	renderShell() {
		const html = `
			<div class="cima-seller-shell">
				<div class="cima-hero-bar">
					<div class="cima-hero-brand">
						<img src="/assets/cima_ve/images/cima-logo-blanco.png" alt="CIMA" class="cima-hero-logo" onerror="this.style.display='none'" />
						<div class="cima-hero-title">
							<h2>Facturación Rápida</h2>
							<p>Emite notas de entrega y consulta inventario y precios.</p>
						</div>
					</div>
					<div class="cima-hero-actions">
						<button type="button" class="cima-btn-start-invoice" data-action="start-invoice">
							+ Nota de Entrega
						</button>
						<button type="button" class="cima-btn-cashea" data-action="show-cashea-qr">
							QR Cashea
						</button>
						<button type="button" class="cima-btn-inventory" data-action="tab-inventory">
							Ver Inventario y Precios
						</button>
						<button type="button" class="cima-btn-inventory" data-action="tab-quotations">
							📋 Cotizaciones
						</button>
						<button type="button" class="cima-btn-inventory" data-action="open-delivery-notes">
							Notas de Entrega
						</button>
						<button type="button" class="cima-btn-inventory" data-action="open-client-consumption" data-admin-only="1" style="display: none;">
							Clientes y Consumo
						</button>
						<button type="button" class="cima-btn-inventory" data-action="open-metrics" data-admin-only="1" style="display: none;">
							Métricas de Ventas
						</button>
						<button type="button" class="cima-btn-inventory" data-action="open-product-loader" data-admin-only="1" style="display: none;">
							Cargar Productos / Lotes
						</button>
					</div>
				</div>

				<div id="cima-result-area"></div>

				<div id="cima-view-facturar">
					<div class="cima-grid-invoice">
						<div class="cima-card">
							<div class="cima-card-title">
								<span>1. Cliente y Productos</span>
								<button type="button" class="btn btn-xs btn-default" data-action="new-customer">
									+ Nuevo Cliente
								</button>
							</div>

							<div class="cima-search-row">
								<input type="text" id="cima-customer-search" class="form-control cima-search-input"
									placeholder="Buscar cliente por nombre o Cédula/RIF..." />
								<select id="cima-customer-select" class="form-control" style="max-width: 240px;">
									<option value="">-- Seleccionar cliente --</option>
								</select>
							</div>
							<div class="cima-search-row" style="margin-top:-4px;margin-bottom:8px;">
								<input type="email" id="cima-customer-email" class="form-control input-sm"
									placeholder="Correo electrónico del cliente (obligatorio)" required />
								<input type="tel" id="cima-customer-phone" class="form-control input-sm"
									placeholder="Teléfono WhatsApp (ej. 04141234567 — obligatorio)" required />
							</div>

							<div class="cima-search-row">
								<select id="cima-price-list" class="form-control" style="max-width: 220px;"></select>
								<select id="cima-warehouse" class="form-control" style="max-width: 220px;"></select>
							</div>

							<div class="cima-search-row">
								<input type="text" id="cima-invoice-item-search" class="form-control cima-search-input"
									placeholder="Buscar producto por código, nombre o categoría..." />
							</div>

							<div id="cima-invoice-item-results" class="cima-product-list">
								<div class="text-muted text-center p-4">Cargando productos...</div>
							</div>
						</div>

						<div class="cima-card">
							<div class="cima-card-title">
								<span>2. Resumen de Nota de Entrega</span>
								<button type="button" class="btn btn-xs btn-default" data-action="clear-cart">
									Limpiar
								</button>
							</div>
							<div id="cima-logged-seller-badge" class="text-muted small mb-2"></div>
							<div id="cima-admin-seller-box" class="form-group mt-1 mb-2" style="display: none;">
								<label class="control-label" for="cima-seller-select" id="cima-seller-select-label">Vendedor asignado (Caja / Admin)</label>
								<select id="cima-seller-select" class="form-control"></select>
							</div>
							<div id="cima-shared-seller-box" class="form-group mt-1 mb-2" style="padding:8px 10px;border:1px dashed #cbd5e1;border-radius:8px;background:#f8fafc;">
								<label class="d-flex align-items-center mb-0" style="gap:8px;cursor:pointer;font-weight:600;font-size:12.5px;">
									<input type="checkbox" id="cima-enable-shared-sale" />
									<span>🤝 Compartir venta entre 2 vendedores</span>
								</label>
								<div id="cima-shared-seller-fields" style="display:none;margin-top:8px;">
									<div class="mb-2">
										<label class="control-label small mb-1" for="cima-co-seller-select">Segundo vendedor (comparte comisión)</label>
										<select id="cima-co-seller-select" class="form-control input-sm"></select>
									</div>
									<div>
										<label class="control-label small mb-1" for="cima-primary-seller-pct">Reparto de comisión (%)</label>
										<select id="cima-primary-seller-pct" class="form-control input-sm">
											<option value="50" selected>50% Principal / 50% Segundo (Partes iguales)</option>
											<option value="60">60% Principal / 40% Segundo</option>
											<option value="70">70% Principal / 30% Segundo</option>
											<option value="40">40% Principal / 60% Segundo</option>
											<option value="30">30% Principal / 70% Segundo</option>
										</select>
									</div>
								</div>
							</div>

							<div id="cima-cart-items">
								<div class="text-muted text-center p-4">
									Agrega productos desde la izquierda para comenzar.
								</div>
							</div>

							<div class="form-group mt-3">
								<label class="control-label">Canal de Venta / Comisión</label>
								<select id="cima-sales-channel" class="form-control"></select>
							</div>

							<div id="cima-service-parts-box" class="form-group mt-2" style="padding:10px;border:1px dashed #94a3b8;border-radius:8px;background:#f8fafc;">
								<label class="d-flex align-items-center mb-0" style="gap:8px;cursor:pointer;font-weight:700;font-size:12.5px;color:#0f172a;">
									<input type="checkbox" id="cima-enable-service-parts" />
									<span>🔧 Repuestos / Inversión Servicio Técnico</span>
								</label>
								<div class="small text-muted" style="margin-left:22px;">Descuenta repuesto de inventario o inversión externa del margen (nunca sale en la factura al cliente).</div>
								<div id="cima-service-parts-fields" style="display:none;margin-top:10px;padding-top:8px;border-top:1px solid #e2e8f0;">
									<div class="mb-2">
										<label class="control-label small mb-1" for="cima-tech-part-search">1. Repuesto de nuestro inventario (descuenta stock internamente)</label>
										<input type="text" id="cima-tech-part-search" class="form-control input-sm" placeholder="Buscar pantalla, batería o repuesto en stock..." />
										<div id="cima-tech-part-results" style="max-height:150px;overflow-y:auto;margin-top:4px;"></div>
										<div id="cima-tech-part-selected" class="mt-2"></div>
									</div>
									<div class="mb-2" style="padding-top:8px;border-top:1px dashed #cbd5e1;">
										<label class="control-label small mb-1" for="cima-tech-ext-cost">2. Repuesto comprado afuera / inversión externa ($ USD)</label>
										<div class="d-flex" style="gap:6px;">
											<input type="number" id="cima-tech-ext-cost" class="form-control input-sm" style="max-width:110px;" min="0" step="0.01" placeholder="0.00" value="" />
											<input type="text" id="cima-tech-ext-detail" class="form-control input-sm" placeholder="Ej: Pantalla A15 - Proveedor X / Tapa trasera iPhone" />
										</div>
									</div>
									<div id="cima-tech-margin-preview" style="background:#eff6ff;border:1px solid #bfdbfe;border-radius:6px;padding:8px 10px;font-size:12px;"></div>
								</div>
							</div>

							<div class="form-group mt-2">
								<label class="control-label">Fecha de Vencimiento <span style="color:#dc2626;">*</span></label>
								<input type="date" id="cima-due-date" class="form-control" required />
							</div>

							<div class="form-group mt-2 cima-discount-toggle-box">
								<div id="cima-auto-discount-row" class="mb-2" style="padding-bottom:8px;border-bottom:1px dashed #cbd5e1;">
									<label class="d-flex align-items-center mb-0" style="gap:8px;cursor:pointer;font-weight:600;">
										<input type="checkbox" id="cima-apply-auto-discount" checked />
										<span>Aplicar descuento automático por monto (&gt; $500)</span>
									</label>
									<div class="small text-muted" style="margin-left:22px;">Desmárcalo si esta cotización o nota no lleva descuento por volumen.</div>
								</div>
								<label class="d-flex align-items-center mb-0" style="gap:8px;cursor:pointer;font-weight:600;">
									<input type="checkbox" id="cima-enable-discount" />
									<span>Habilitar descuento manual (%)</span>
								</label>
								<div id="cima-manual-discount-box" style="display:none;margin-top:8px;">
									<div class="input-group input-group-sm">
										<input type="number" id="cima-discount-pct" class="form-control" min="0" max="100" step="0.01" placeholder="Ej: 10" value="0" />
										<span class="input-group-addon cima-discount-addon">%</span>
									</div>
								</div>
							</div>

							<div id="cima-preventa-vip-box" class="form-group mt-2" style="padding:10px;border:1.5px solid #f59e0b;border-radius:8px;background:#fffbeb;">
								<label class="d-flex align-items-center mb-0" style="gap:8px;cursor:pointer;font-weight:700;font-size:12.5px;color:#92400e;">
									<input type="checkbox" id="cima-enable-preventa-vip" />
									<span>🌟 Reserva Preventa VIP (40% / 60% · Solo Divisas USD)</span>
								</label>
								<div class="small" style="margin-left:22px;color:#78350f;">Reserva stock en tránsito sin descontar inventario, incluye datos Zelle/Binance y omite Bs.</div>
								<div id="cima-vip-eligibility-box" style="display:none;margin-top:8px;"></div>
								<div id="cima-vip-exception-box" style="display:none;margin-top:8px;">
									<label class="control-label small mb-1" for="cima-vip-exception-note" style="color:#9a3412;">Compromiso / nota de excepción (opcional — el filtro es sugerido)</label>
									<input type="text" id="cima-vip-exception-note" class="form-control input-sm" placeholder="Ej: Cliente se compromete a ponerse al día antes del viernes" />
								</div>
							</div>

							<div class="cima-summary-box" id="cima-tax-summary">
								<div class="cima-summary-line"><span>Subtotal:</span><strong>0.00</strong></div>
								<div class="cima-summary-total"><span>TOTAL:</span><span>0.00</span></div>
							</div>

							<button type="button" id="cima-btn-emit" class="cima-btn-emit" disabled>
								EMITIR NOTA DE ENTREGA
							</button>
							<button type="button" id="cima-btn-quote" class="btn btn-info btn-block mt-2" style="font-weight:700;padding:10px 14px;border-radius:10px;" disabled>
								📋 GUARDAR COMO COTIZACIÓN (Sin descontar stock)
							</button>
						</div>
					</div>
				</div>

				<div id="cima-view-inventario" style="display: none;">
					<div class="cima-card">
						<div class="cima-card-title">
							<span>Inventario y Precios</span>
							<button type="button" class="btn btn-sm btn-primary" data-action="start-invoice">
								Ir a Facturar
							</button>
						</div>
						<div class="cima-search-row">
							<input type="text" id="cima-inv-search" class="form-control cima-search-input"
								placeholder="Buscar por código, nombre o categoría..." />
							<select id="cima-inv-price-list" class="form-control" style="max-width: 220px;"></select>
							<select id="cima-inv-warehouse" class="form-control" style="max-width: 220px;"></select>
						</div>
						<div class="table-responsive">
							<table class="table table-bordered table-hover">
								<thead>
									<tr>
										<th>Código</th>
										<th>Producto</th>
										<th>Categoría</th>
										<th class="text-right">Stock</th>
										<th class="text-right">Precio</th>
										<th class="text-center">Acción</th>
									</tr>
								</thead>
								<tbody id="cima-inv-table-body">
									<tr><td colspan="6" class="text-center text-muted">Cargando inventario...</td></tr>
								</tbody>
							</table>
						</div>
					</div>
				</div>

				<div id="cima-view-quotations" style="display: none;">
					<div class="cima-card">
						<div class="cima-card-title">
							<span>📋 Cotizaciones y Reservas Preventa VIP (No descuentan inventario)</span>
							<div class="d-flex" style="gap: 6px;">
								<button type="button" class="btn btn-sm btn-warning" data-action="open-preventa-quotas" style="font-weight:700;">
									📊 Cupos VIP
								</button>
								<button type="button" class="btn btn-sm btn-default" data-action="reload-quotations">
									Actualizar
								</button>
								<button type="button" class="btn btn-sm btn-primary" data-action="start-invoice">
									+ Nueva Cotización
								</button>
							</div>
						</div>
						<div class="cima-search-row">
							<input type="text" id="cima-qtn-search" class="form-control cima-search-input"
								placeholder="Buscar cotización por número o cliente..." />
							<select id="cima-qtn-status" class="form-control" style="max-width: 220px;">
								<option value="">Todos los estados</option>
								<option value="Open">Abiertas</option>
								<option value="Ordered">Convertidas a Nota</option>
							</select>
						</div>
						<div class="table-responsive">
							<table class="table table-bordered table-hover">
								<thead>
									<tr>
										<th>N° Cotización</th>
										<th>Fecha / Válida hasta</th>
										<th>Cliente</th>
										<th>Asesor</th>
										<th class="text-center">Ítems</th>
										<th class="text-right">Total</th>
										<th class="text-center">Estado</th>
										<th class="text-center">Acciones</th>
									</tr>
								</thead>
								<tbody id="cima-qtn-table-body">
									<tr><td colspan="8" class="text-center text-muted">Cargando cotizaciones...</td></tr>
								</tbody>
							</table>
						</div>
					</div>
				</div>
			</div>
		`;

		this.wrapper.find(".layout-main-section").html(html);
	}

	showCasheaQrModal() {
		const d = new frappe.ui.Dialog({
			title: "Pago con Cashea — Código QR Oficial",
			fields: [
				{
					fieldtype: "HTML",
					options: `
						<div class="cima-cashea-qr-card" style="margin-top:0;">
							<div style="font-weight:700;font-size:15px;color:#1c2532;">Cimaelectronic ve, C.A - Caja 1</div>
							<div style="font-size:12px;color:#5c6b73;margin-bottom:6px;">RIF: J501934070</div>
							<img src="/assets/cima_ve/images/cashea-qr.png" alt="Código QR Cashea GOHAQN" />
							<div style="font-size:12px;color:#5c6b73;margin-top:6px;">Código de comercio Cashea</div>
							<div class="cima-cashea-code">GOHAQN</div>
							<div style="font-size:12px;color:#475569;margin-top:10px;">
								El cliente escanea este QR desde la app de Cashea o ingresa el código <strong>GOHAQN</strong>.
							</div>
						</div>
					`,
				},
			],
			primary_action_label: "Cerrar",
			primary_action: () => d.hide(),
		});
		d.show();
	}

	bindEvents() {
		const root = this.wrapper;

		root.on("click", "[data-action='start-invoice']", () => {
			this.switchTab("facturar");
			root.find("#cima-invoice-item-search").focus();
		});

		root.on("click", "[data-action='tab-inventory']", () => {
			this.switchTab("inventario");
		});

		root.on("click", "[data-action='tab-quotations']", () => {
			this.switchTab("cotizaciones");
		});

		root.on("click", "[data-action='reload-quotations']", () => {
			this.loadQuotations();
		});

		root.on("click", "[data-action='open-preventa-quotas']", () => {
			this.openPreventaQuotasDialog();
		});

		root.on("click", "[data-action='open-delivery-notes']", () => {
			frappe.set_route("notas-entrega");
		});

		root.on("click", "[data-action='open-client-consumption']", () => {
			if (!this.isAdmin()) return;
			frappe.set_route("clientes-consumo");
		});

		root.on("click", "[data-action='open-metrics']", () => {
			if (!this.isAdmin()) return;
			frappe.set_route("metricas-ventas");
		});

		root.on("click", "[data-action='show-cashea-qr']", () => {
			this.showCasheaQrModal();
		});

		root.on("click", "[data-action='open-product-loader']", () => {
			if (!this.isAdmin()) return;
			frappe.set_route("carga-productos");
		});

		root.on("click", "[data-action='clear-cart']", () => {
			clearTimeout(this._pricingTimer);
			this._pricingSeq += 1;
			const defaultAuto = this.state.bootstrap?.auto_discount_enabled !== false;
			this.state.cart = [];
			this.state.clientPackageDraft = false;
			this.state.applyAutoDiscount = defaultAuto;
			this.state.manualDiscountEnabled = false;
			this.state.manualDiscountPct = 0;
			root.find("#cima-apply-auto-discount").prop("checked", defaultAuto);
			root.find("#cima-enable-discount").prop("checked", false);
			root.find("#cima-discount-pct").val("0");
			root.find("#cima-manual-discount-box").hide();
			this.resetSharedSaleControls();
			this.resetServicePartsControls();
			this.resetPreventaVipControls();
			this.state.lastInvoiceResult = null;
			this.state.lastQuotationResult = null;
			this.renderResultBanner();
			this.renderCart();
		});

		root.on("click", "[data-action='new-customer']", () => {
			this.openNewCustomerDialog();
		});

		let inventorySearchTimer = null;
		root.on("input", "#cima-invoice-item-search, #cima-inv-search", () => {
			clearTimeout(inventorySearchTimer);
			inventorySearchTimer = setTimeout(() => this.loadInventory(), 220);
		});

		let custSearchTimer = null;
		root.on("input", "#cima-customer-search", (e) => {
			clearTimeout(custSearchTimer);
			custSearchTimer = setTimeout(() => {
				this.loadCustomers($(e.target).val());
			}, 220);
		});

		root.on("change", "#cima-customer-select", (e) => {
			this.state.selectedCustomer = $(e.target).val() || null;
			const opt = $(e.target).find("option:selected");
			const optEmail = opt.attr("data-email") || "";
			const optPhone = opt.attr("data-phone") || "";
			this.wrapper.find("#cima-customer-email").val(optEmail);
			this.wrapper.find("#cima-customer-phone").val(optPhone);
			this.renderCart();
			this.refreshCartPricing();
			if (this.state.isPreventaVip) {
				this.checkVipEligibility();
			}
		});

		root.on("change", "#cima-price-list, #cima-inv-price-list", (e) => {
			this.state.priceList = $(e.target).val();
			root.find("#cima-price-list").val(this.state.priceList);
			root.find("#cima-inv-price-list").val(this.state.priceList);
			const isVipList = this.isPreventaPriceListName(this.state.priceList);
			if (isVipList && !this.state.isPreventaVip) {
				this.setPreventaVipMode(true, { fromPriceList: true });
			} else if (!isVipList && this.state.isPreventaVip) {
				this.setPreventaVipMode(false, { fromPriceList: true });
			}
			this.loadInventory();
			this.refreshCartPricing();
		});

		root.on("change", "#cima-enable-preventa-vip", (e) => {
			this.setPreventaVipMode($(e.target).is(":checked"), { fromPriceList: false });
		});

		root.on("input change", "#cima-vip-exception-note", (e) => {
			this.state.vipExceptionNote = ($(e.target).val() || "").trim();
		});

		root.on("change", "#cima-warehouse, #cima-inv-warehouse", (e) => {
			this.state.warehouse = $(e.target).val();
			root.find("#cima-warehouse").val(this.state.warehouse);
			root.find("#cima-inv-warehouse").val(this.state.warehouse);
			this.loadInventory();
			this.refreshCartPricing();
		});

		root.on("change", "#cima-seller-select", (e) => {
			const sel = $(e.target);
			const userVal = (sel.val() || "").trim();
			const opt = sel.find("option:selected");
			const spVal = (opt.attr("data-sales-person") || "").trim();
			const fullVal = (opt.attr("data-fullname") || userVal).trim();
			this.state.selectedSellerUser = userVal;
			this.state.selectedSalesPerson = spVal;
			if (!userVal && this.requiresSellerSelection()) {
				this.wrapper.find("#cima-logged-seller-badge").html(
					`<span style="color:#b45309;font-weight:600;">Selecciona el vendedor antes de emitir</span>`
				);
			} else {
				this.wrapper.find("#cima-logged-seller-badge").html(
					`Vendedor asignado: <strong>${frappe.utils.escape_html(fullVal)}</strong>`
				);
			}
			this.updateEmitButtonState();
			this.refreshCoSellerOptions();
		});

		root.on("change", "#cima-enable-shared-sale", (e) => {
			const enabled = $(e.target).is(":checked");
			this.state.sharedSaleEnabled = enabled;
			root.find("#cima-shared-seller-fields").toggle(enabled);
			if (!enabled) {
				this.state.coSellerUser = "";
				root.find("#cima-co-seller-select").val("");
			} else {
				this.refreshCoSellerOptions();
			}
		});

		root.on("change", "#cima-co-seller-select", (e) => {
			this.state.coSellerUser = ($(e.target).val() || "").trim();
		});

		root.on("change", "#cima-primary-seller-pct", (e) => {
			const val = parseFloat($(e.target).val());
			this.state.primarySellerPct = !isNaN(val) && val >= 1 && val <= 99 ? val : 50;
		});

		root.on("change", "#cima-sales-channel", (e) => {
			const selected = $(e.target).val() || "";
			this.state.commissionOption = selected;
			const rules = this.state.bootstrap?.commission_rules || [];
			const matched = rules.find((r) => r.label === selected || r.channel === selected);
			this.state.salesChannel = matched ? matched.channel : selected;
			if (this.isMarginCommissionRule(matched || { label: selected, channel: this.state.salesChannel })) {
				this.state.servicePartsEnabled = true;
				root.find("#cima-enable-service-parts").prop("checked", true);
				root.find("#cima-service-parts-fields").show();
			}
			this.updateServiceMarginPreview();
		});

		root.on("change", "#cima-enable-service-parts", (e) => {
			const enabled = $(e.target).is(":checked");
			this.state.servicePartsEnabled = enabled;
			root.find("#cima-service-parts-fields").toggle(enabled);
			if (!enabled) {
				this.state.serviceInternalParts = [];
				this.state.servicePartSearchResults = [];
				this.state.serviceExternalCost = 0;
				this.state.serviceExternalDetail = "";
				root.find("#cima-tech-part-search").val("");
				root.find("#cima-tech-part-results").empty();
				root.find("#cima-tech-ext-cost").val("");
				root.find("#cima-tech-ext-detail").val("");
				this.renderSelectedServiceParts();
			} else {
				this.searchServiceParts(root.find("#cima-tech-part-search").val() || "");
				this.updateServiceMarginPreview();
			}
		});

		root.on("input", "#cima-tech-part-search", (e) => {
			const q = $(e.target).val() || "";
			clearTimeout(this._servicePartTimer);
			this._servicePartTimer = setTimeout(() => this.searchServiceParts(q), 220);
		});

		root.on("click", "[data-add-tech-part]", (e) => {
			const code = $(e.currentTarget).attr("data-add-tech-part");
			const part = (this.state.servicePartSearchResults || []).find((p) => p.item_code === code);
			if (part) {
				this.addServiceInternalPart(part);
			}
		});

		root.on("click", "[data-remove-tech-part]", (e) => {
			const code = $(e.currentTarget).attr("data-remove-tech-part");
			this.state.serviceInternalParts = (this.state.serviceInternalParts || []).filter((p) => p.item_code !== code);
			this.renderSelectedServiceParts();
			this.updateServiceMarginPreview();
		});

		root.on("change input", "[data-tech-part-qty]", (e) => {
			const code = $(e.currentTarget).attr("data-tech-part-qty");
			let qty = parseFloat($(e.currentTarget).val());
			if (isNaN(qty) || qty <= 0) qty = 1;
			const row = (this.state.serviceInternalParts || []).find((p) => p.item_code === code);
			if (row) {
				if (row.stock_qty > 0 && qty > row.stock_qty) qty = row.stock_qty;
				row.qty = qty;
			}
			this.updateServiceMarginPreview();
		});

		root.on("input change", "#cima-tech-ext-cost", (e) => {
			let val = parseFloat($(e.target).val());
			if (isNaN(val) || val < 0) val = 0;
			this.state.serviceExternalCost = Number(val.toFixed(2));
			this.updateServiceMarginPreview();
		});

		root.on("input change", "#cima-tech-ext-detail", (e) => {
			this.state.serviceExternalDetail = ($(e.target).val() || "").trim();
		});

		root.on("change input", "#cima-due-date", (e) => {
			this.state.dueDate = ($(e.target).val() || "").trim();
			this.updateEmitButtonState();
		});

		root.on("change", "#cima-apply-auto-discount", (e) => {
			this.state.applyAutoDiscount = $(e.target).is(":checked");
			this.updateSummaryFromCart();
		});

		root.on("change", "#cima-enable-discount", (e) => {
			const enabled = $(e.target).is(":checked");
			this.state.manualDiscountEnabled = enabled;
			root.find("#cima-manual-discount-box").toggle(enabled);
			if (enabled) {
				setTimeout(() => root.find("#cima-discount-pct").focus().select(), 50);
			}
			this.updateSummaryFromCart();
		});

		root.on("input change", "#cima-discount-pct", (e) => {
			let val = parseFloat($(e.target).val());
			if (isNaN(val) || val < 0) val = 0;
			if (val > 100) val = 100;
			this.state.manualDiscountPct = val;
			this.updateSummaryFromCart();
		});

		root.on("click", "[data-add-item]", (e) => {
			const code = $(e.currentTarget).attr("data-add-item");
			const item = this.state.inventoryItems.find((r) => r.item_code === code);
			if (item) {
				this.addItemToCart(item);
				this.switchTab("facturar");
			}
		});

		root.on("click", "[data-add-custom-price]", (e) => {
			const code = $(e.currentTarget).attr("data-add-custom-price");
			const item = this.state.inventoryItems.find((r) => r.item_code === code);
			if (item) {
				this.addItemToCart(item);
				this.switchTab("facturar");
				this.openCustomPriceDialog(code);
			}
		});

		root.on("click", "[data-edit-price]", (e) => {
			const code = $(e.currentTarget).attr("data-edit-price");
			this.openCustomPriceDialog(code);
		});

		root.on("click", "[data-qty-delta]", (e) => {
			const code = $(e.currentTarget).attr("data-item-code");
			const delta = parseFloat($(e.currentTarget).attr("data-qty-delta"));
			this.updateCartQty(code, delta);
		});

		root.on("focus", "[data-qty-input]", (e) => {
			e.target.select();
		});

		root.on("keydown", "[data-qty-input]", (e) => {
			if (e.key === "Enter") {
				e.preventDefault();
				$(e.target).blur();
			}
		});

		root.on("input", "[data-qty-input]", (e) => {
			const code = $(e.currentTarget).attr("data-qty-input");
			const val = parseFloat($(e.currentTarget).val());
			if (!isNaN(val) && val > 0) {
				this.setCartQty(code, val, { skipRender: true, debouncePricing: true });
			}
		});

		root.on("change", "[data-qty-input]", (e) => {
			const code = $(e.currentTarget).attr("data-qty-input");
			let val = parseFloat($(e.currentTarget).val());
			if (isNaN(val) || val <= 0) {
				val = 1;
				$(e.currentTarget).val(1);
			}
			this.setCartQty(code, val, { skipRender: false, debouncePricing: false });
		});

		root.on("click", "[data-remove-item]", (e) => {
			const code = $(e.currentTarget).attr("data-remove-item");
			this.state.cart = this.state.cart.filter((c) => c.item_code !== code);
			if (!this.state.cart.length) this.state.clientPackageDraft = false;
			this.renderCart();
			this.refreshCartPricing();
		});

		root.on("click", "#cima-btn-emit", () => {
			this.submitQuickInvoice();
		});

		root.on("click", "#cima-btn-quote", () => {
			this.submitQuickQuotation();
		});

		let qtnSearchTimer = null;
		root.on("input", "#cima-qtn-search", () => {
			clearTimeout(qtnSearchTimer);
			qtnSearchTimer = setTimeout(() => this.loadQuotations(), 220);
		});

		root.on("change", "#cima-qtn-status", () => {
			this.loadQuotations();
		});

		root.on("click", "[data-qtn-pdf]", (e) => {
			const qName = $(e.currentTarget).attr("data-qtn-pdf");
			if (qName) this.openQuotationViewer(qName);
		});

		root.on("click", "[data-qtn-deposit]", (e) => {
			const qName = $(e.currentTarget).attr("data-qtn-deposit");
			if (qName) this.openRecordPreventaDepositDialog(qName);
		});

		root.on("click", "[data-qtn-convert]", (e) => {
			const qName = $(e.currentTarget).attr("data-qtn-convert");
			if (qName) this.openConvertQuotationDialog(qName);
		});

		root.on("click", "[data-qtn-cancel]", (e) => {
			const qName = $(e.currentTarget).attr("data-qtn-cancel");
			if (qName) this.cancelQuotation(qName);
		});
	}

	switchTab(tab) {
		if (tab === this.state.activeTab) return;
		this.state.activeTab = tab;
		const showFacturar = tab === "facturar";
		const showInv = tab === "inventario";
		const showQtn = tab === "cotizaciones";
		this.wrapper.find("#cima-view-facturar").toggle(showFacturar);
		this.wrapper.find("#cima-view-inventario").toggle(showInv);
		this.wrapper.find("#cima-view-quotations").toggle(showQtn);
		this.wrapper.find("[data-action='tab-inventory']").toggleClass("active", showInv);
		this.wrapper.find("[data-action='tab-quotations']").toggleClass("active", showQtn);
		if (showQtn) {
			this.loadQuotations();
		} else {
			this.loadInventory();
		}
	}

	loadBootstrap() {
		frappe.call({
			method: "cima_ve.api.seller_pos.get_seller_bootstrap",
			callback: (r) => {
				if (!r.message) return;
				this.state.bootstrap = r.message;
				this.syncAdminVisibility();
				this.state.priceList = r.message.default_price_list || "";
				this.state.warehouse = r.message.default_warehouse || "";
				this.state.salesChannel = r.message.default_sales_channel || "Detal";
				const globalAutoDisc = r.message.auto_discount_enabled !== false;
				this.state.applyAutoDiscount = globalAutoDisc;
				this.wrapper.find("#cima-apply-auto-discount").prop("checked", globalAutoDisc);
				this.wrapper.find("#cima-auto-discount-row").toggle(globalAutoDisc);

				const plOptions = (r.message.price_lists || [])
					.map((pl) => `<option value="${frappe.utils.escape_html(pl.name)}">${frappe.utils.escape_html(pl.name)} (${pl.currency})</option>`)
					.join("");
				const whOptions =
					`<option value="">Todos los almacenes</option>` +
					(r.message.warehouses || [])
						.map((w) => `<option value="${frappe.utils.escape_html(w.name)}">${frappe.utils.escape_html(w.warehouse_name || w.name)}</option>`)
						.join("");
				const rules = (r.message.commission_rules && r.message.commission_rules.length)
					? r.message.commission_rules
					: [];
				let chOptions = "";
				if (rules.length) {
					const defChannel = (r.message.default_sales_channel || "Detal").toLowerCase();
					const defRule = rules.find((ru) => (ru.channel || "").toLowerCase() === defChannel) || rules[0];
					this.state.commissionOption = defRule.label;
					this.state.salesChannel = defRule.channel || defRule.label;
					chOptions = rules
						.map((ru) => `<option value="${frappe.utils.escape_html(ru.label)}">${frappe.utils.escape_html(ru.label)}</option>`)
						.join("");
				} else {
					const chList = (r.message.sales_channels && r.message.sales_channels.length)
						? r.message.sales_channels
						: ["Detal", "Mayor", "Meta Ads"];
					this.state.commissionOption = this.state.salesChannel;
					chOptions = chList
						.map((ch) => `<option value="${frappe.utils.escape_html(ch)}">${frappe.utils.escape_html(ch)}</option>`)
						.join("");
				}
				if (!/mercadolibre/i.test(chOptions)) {
					chOptions += `<option value="MercadoLibre">MercadoLibre (Sin comisión)</option>`;
				}
				if (!/consumo interno/i.test(chOptions)) {
					chOptions += `<option value="Consumo Interno">Consumo Interno / Equipo (Sin comisión)</option>`;
				}

				this.wrapper.find("#cima-price-list, #cima-inv-price-list").html(plOptions).val(this.state.priceList);
				this.wrapper.find("#cima-warehouse, #cima-inv-warehouse").html(whOptions).val(this.state.warehouse);
				this.wrapper.find("#cima-sales-channel").html(chOptions).val(this.state.commissionOption || this.state.salesChannel);

				const sellerOptions = Array.isArray(r.message.seller_options) ? r.message.seller_options : [];
				const currentUser = r.message.current_user || frappe.session.user || "";
				const sellerFull = r.message.current_user_fullname || frappe.session.user_fullname || currentUser;
				const mustSelectSeller = this.requiresSellerSelection();
				this.state.selectedSellerUser = mustSelectSeller ? "" : currentUser;
				this.state.selectedSalesPerson = mustSelectSeller ? "" : (r.message.default_sales_person || "");

				if (this.canSelectSeller() && sellerOptions.length) {
					const placeholderOpt = mustSelectSeller
						? `<option value="">-- Selecciona el vendedor --</option>`
						: "";
					const optsHtml = placeholderOpt + sellerOptions
						.map((s) => {
							const sUser = s.user || "";
							const sFull = s.fullname || sUser;
							const sSp = s.sales_person || "";
							const isCurrent = sUser.toLowerCase() === currentUser.toLowerCase();
							const spTag = sSp && sSp.toLowerCase() !== sFull.toLowerCase() ? ` · ${sSp}` : "";
							const suffix = isCurrent ? " (Caja / Actual)" : spTag;
							return `<option value="${frappe.utils.escape_html(sUser)}" data-sales-person="${frappe.utils.escape_html(sSp)}" data-fullname="${frappe.utils.escape_html(sFull)}">${frappe.utils.escape_html(sFull)}${frappe.utils.escape_html(suffix)}</option>`;
						})
						.join("");
					this.wrapper.find("#cima-seller-select-label").html(
						mustSelectSeller
							? `Vendedor que realiza la venta <span style="color:#dc2626;">*</span>`
							: "Vendedor asignado (Caja / Admin)"
					);
					this.wrapper.find("#cima-seller-select").html(optsHtml).val(mustSelectSeller ? "" : currentUser);
					this.wrapper.find("#cima-admin-seller-box").show();
					if (mustSelectSeller) {
						this.wrapper.find("#cima-logged-seller-badge").html(
							`<span style="color:#b45309;font-weight:600;">Selecciona el vendedor antes de emitir</span>`
						);
					} else {
						const selOpt = this.wrapper.find("#cima-seller-select option:selected");
						this.state.selectedSalesPerson = (selOpt.attr("data-sales-person") || r.message.default_sales_person || "").trim();
						this.wrapper.find("#cima-logged-seller-badge").html(
							`Vendedor asignado: <strong>${frappe.utils.escape_html(sellerFull)}</strong>`
						);
					}
				} else {
					this.wrapper.find("#cima-admin-seller-box").hide();
					this.wrapper.find("#cima-logged-seller-badge").html(
						`Vendedor: <strong>${frappe.utils.escape_html(sellerFull)}</strong>`
					);
				}

				this._inventoryReady = true;
				this.refreshCoSellerOptions();
				this.loadInventory();
				this.updateSummaryFromCart();
				if (this.pendingClientPackageDraft) {
					const draft = this.pendingClientPackageDraft;
					this.pendingClientPackageDraft = null;
					this.offerClientPackageDraft(draft);
				}
			},
		});
	}

	getBsRate() {
		const fx = this.state.bootstrap?.exchange_rate || {};
		return Number(fx.adjusted_rate || fx.bcv_rate || 0);
	}

	resetSharedSaleControls() {
		this.state.sharedSaleEnabled = false;
		this.state.coSellerUser = "";
		this.state.primarySellerPct = 50;
		this.wrapper.find("#cima-enable-shared-sale").prop("checked", false);
		this.wrapper.find("#cima-co-seller-select").val("");
		this.wrapper.find("#cima-primary-seller-pct").val("50");
		this.wrapper.find("#cima-shared-seller-fields").hide();
	}

	resetServicePartsControls() {
		this.state.servicePartsEnabled = false;
		this.state.serviceInternalParts = [];
		this.state.servicePartSearchResults = [];
		this.state.serviceExternalCost = 0;
		this.state.serviceExternalDetail = "";
		this.wrapper.find("#cima-enable-service-parts").prop("checked", false);
		this.wrapper.find("#cima-service-parts-fields").hide();
		this.wrapper.find("#cima-tech-part-search").val("");
		this.wrapper.find("#cima-tech-part-results").empty();
		this.wrapper.find("#cima-tech-part-selected").empty();
		this.wrapper.find("#cima-tech-ext-cost").val("");
		this.wrapper.find("#cima-tech-ext-detail").val("");
		this.wrapper.find("#cima-tech-margin-preview").empty();
	}

	isPreventaPriceListName(name) {
		return String(name || "").trim().toLowerCase().includes("preventa");
	}

	setPreventaVipMode(enabled, { fromPriceList = false } = {}) {
		const isVip = Boolean(enabled);
		this.state.isPreventaVip = isVip;
		this.wrapper.find("#cima-enable-preventa-vip").prop("checked", isVip);
		if (isVip) {
			this.state.applyAutoDiscount = false;
			this.wrapper.find("#cima-apply-auto-discount").prop("checked", false);
			this.checkVipEligibility();
		} else {
			this.state.vipEligibility = null;
			this.state.vipExceptionNote = "";
			this.wrapper.find("#cima-vip-exception-note").val("");
			this.wrapper.find("#cima-vip-eligibility-box").hide().empty();
			this.wrapper.find("#cima-vip-exception-box").hide();
			if (fromPriceList) {
				const defaultAuto = this.state.bootstrap?.auto_discount_enabled !== false;
				this.state.applyAutoDiscount = defaultAuto;
				this.wrapper.find("#cima-apply-auto-discount").prop("checked", defaultAuto);
			}
		}
		this.updateQuoteButtonLabel();
		this.updateSummaryFromCart();
		this.updateEmitButtonState();
	}

	resetPreventaVipControls() {
		this.state.vipExceptionNote = "";
		this.wrapper.find("#cima-vip-exception-note").val("");
		const stayVip = this.isPreventaPriceListName(this.state.priceList);
		this.setPreventaVipMode(stayVip, { fromPriceList: true });
	}

	updateQuoteButtonLabel() {
		const btn = this.wrapper.find("#cima-btn-quote");
		if (this.state.isPreventaVip) {
			btn.text("🌟 GUARDAR RESERVA PREVENTA VIP (40%/60% · Sin descontar stock)");
			btn.css({
				background: "#0f172a",
				borderColor: "#d4a017",
				color: "#fcd34d",
			});
		} else {
			btn.text("📋 GUARDAR COMO COTIZACIÓN (Sin descontar stock)");
			btn.css({
				background: "",
				borderColor: "",
				color: "",
			});
		}
	}

	checkVipEligibility() {
		const box = this.wrapper.find("#cima-vip-eligibility-box");
		const excBox = this.wrapper.find("#cima-vip-exception-box");
		if (!this.state.isPreventaVip) {
			box.hide().empty();
			excBox.hide();
			return;
		}
		const cust = (this.state.selectedCustomer || "").trim();
		if (!cust) {
			this.state.vipEligibility = null;
			box.html(
				`<div class="small" style="padding:6px 8px;background:#fefce8;border:1px dashed #ca8a04;border-radius:6px;color:#854d0e;">Selecciona un cliente para verificar requisitos sugeridos VIP (compra en los últimos 30 días y sin mora).</div>`
			).show();
			excBox.hide();
			return;
		}
		const seq = ++this._vipEligSeq;
		box.html(`<div class="small text-muted" style="padding:4px 6px;">Verificando historial VIP del cliente...</div>`).show();
		frappe.call({
			method: "cima_ve.api.quotations.check_preventa_vip_eligibility",
			args: { customer: cust },
			callback: (r) => {
				if (seq !== this._vipEligSeq || !this.state.isPreventaVip) return;
				const res = r.message || {};
				this.state.vipEligibility = res;
				if (res.eligible) {
					const lastTxt = res.last_purchase_date
						? `Última compra: ${frappe.utils.escape_html(res.last_purchase_date)} (hace ${Number(res.days_since_last_purchase || 0)} días)`
						: "Cliente activo";
					box.html(`
						<div style="padding:7px 9px;background:#ecfdf5;border:1px solid #10b981;border-radius:6px;color:#065f46;font-size:12px;">
							<strong>✅ Cliente cumple requisitos VIP sugeridos</strong>
							<div class="small">${lastTxt} · Sin facturas abiertas ni mora.</div>
						</div>
					`).show();
					excBox.hide();
				} else {
					const warns = Array.isArray(res.warnings) ? res.warnings : [];
					const listHtml = warns.map((w) => `<li>${frappe.utils.escape_html(w)}</li>`).join("");
					box.html(`
						<div style="padding:7px 9px;background:#fff7ed;border:1px solid #f59e0b;border-radius:6px;color:#9a3412;font-size:12px;">
							<strong>⚠️ Aviso sugerido VIP (no bloquea la reserva):</strong>
							<ul style="margin:4px 0 4px 18px;padding:0;">${listHtml}</ul>
							<div class="small" style="color:#7c2d12;">Puedes guardar la reserva igualmente si el cliente se compromete a cumplir.</div>
						</div>
					`).show();
					excBox.show();
				}
			},
			error: () => {
				if (seq !== this._vipEligSeq || !this.state.isPreventaVip) return;
				box.html(
					`<div class="small text-muted" style="padding:4px 6px;">No se pudo consultar el historial VIP (puedes continuar con la reserva).</div>`
				).show();
				excBox.show();
			},
		});
	}

	getActiveCommissionRule() {
		const rules = this.state.bootstrap?.commission_rules || [];
		const selected = (this.state.commissionOption || this.state.salesChannel || "").trim();
		return rules.find((r) => r.label === selected || r.channel === selected) || null;
	}

	isMarginCommissionRule(rule) {
		if (!rule) return false;
		const basis = String(rule.basis || "").trim().toLowerCase();
		if (basis === "margin" || basis === "margen") return true;
		if (basis === "sale" || basis === "venta") return false;
		const hint = `${rule.label || ""} ${rule.channel || ""}`.toLowerCase();
		return hint.includes("margen") || hint.includes("servicio t") || hint.includes("técnico") || hint.includes("tecnico");
	}

	searchServiceParts(query = "") {
		frappe.call({
			method: "cima_ve.api.delivery_notes.search_service_parts",
			args: {
				query: (query || "").trim(),
				warehouse: this.state.warehouse || "",
				price_list: this.state.priceList || "",
				limit: 20,
			},
			callback: (r) => {
				this.state.servicePartSearchResults = r.message || [];
				this.renderServicePartSearchResults();
			},
		});
	}

	renderServicePartSearchResults() {
		const box = this.wrapper.find("#cima-tech-part-results");
		const rows = this.state.servicePartSearchResults || [];
		if (!rows.length) {
			box.html(`<div class="small text-muted p-1">Sin repuestos con stock para esa búsqueda.</div>`);
			return;
		}
		box.html(
			rows
				.map((p) => {
					const codeEsc = frappe.utils.escape_html(p.item_code);
					const nameEsc = frappe.utils.escape_html(p.item_name || p.item_code);
					const stock = Number(p.stock_qty || 0);
					const price = Number(p.unit_price || 0);
					const plTag = p.price_list_used ? ` (${frappe.utils.escape_html(p.price_list_used)})` : "";
					return `
						<div style="display:flex;justify-content:space-between;align-items:center;gap:6px;padding:4px 6px;border-bottom:1px solid #e2e8f0;background:#fff;font-size:11.5px;">
							<div style="min-width:0;">
								<div style="font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;">${nameEsc}</div>
								<div class="text-muted" style="font-size:10.5px;">${codeEsc} · Stock: ${stock} · Precio: $${price.toFixed(2)}${plTag}</div>
							</div>
							<button type="button" class="btn btn-xs btn-primary" data-add-tech-part="${codeEsc}">+ Usar</button>
						</div>
					`;
				})
				.join("")
		);
	}

	addServiceInternalPart(part) {
		const list = this.state.serviceInternalParts || [];
		const existing = list.find((p) => p.item_code === part.item_code);
		const maxStock = Number(part.stock_qty || 0);
		if (existing) {
			if (maxStock <= 0 || existing.qty + 1 <= maxStock) {
				existing.qty += 1;
			} else {
				frappe.show_alert({ message: `Stock máximo disponible: ${maxStock}`, indicator: "orange" });
			}
		} else {
			list.push({
				item_code: part.item_code,
				item_name: part.item_name || part.item_code,
				qty: 1,
				stock_qty: maxStock,
				unit_price: Number(part.unit_price || 0),
			});
		}
		this.state.serviceInternalParts = list;
		this.renderSelectedServiceParts();
		this.updateServiceMarginPreview();
	}

	renderSelectedServiceParts() {
		const box = this.wrapper.find("#cima-tech-part-selected");
		const list = this.state.serviceInternalParts || [];
		if (!list.length) {
			box.empty();
			return;
		}
		box.html(
			list
				.map((p) => {
					const codeEsc = frappe.utils.escape_html(p.item_code);
					const nameEsc = frappe.utils.escape_html(p.item_name || p.item_code);
					const linePrice = Number(p.qty || 0) * Number(p.unit_price || 0);
					return `
						<div style="display:flex;justify-content:space-between;align-items:center;gap:6px;padding:4px 6px;margin-bottom:4px;background:#ecfdf5;border:1px solid #a7f3d0;border-radius:6px;font-size:11.5px;">
							<div style="min-width:0;">
								<strong>${nameEsc}</strong>
								<div class="text-muted" style="font-size:10.5px;">${codeEsc} · Precio repuesto: $${linePrice.toFixed(2)}</div>
							</div>
							<div style="display:flex;align-items:center;gap:4px;">
								<input type="number" class="form-control input-sm" style="width:54px;padding:2px 4px;height:24px;" min="1" max="${Math.max(Number(p.stock_qty || 1), 1)}" step="1" data-tech-part-qty="${codeEsc}" value="${p.qty}" />
								<button type="button" class="btn btn-xs btn-danger" data-remove-tech-part="${codeEsc}">×</button>
							</div>
						</div>
					`;
				})
				.join("")
		);
	}

	updateServiceMarginPreview(finalTotalOverride = null) {
		const box = this.wrapper.find("#cima-tech-margin-preview");
		if (!this.state.servicePartsEnabled) {
			box.empty();
			return;
		}
		let finalTotal = finalTotalOverride;
		if (finalTotal === null || finalTotal === undefined) {
			const base = this.state.cart.reduce((acc, r) => acc + r.qty * r.rate, 0);
			finalTotal = this.computeGlobalDiscounts(base).finalTotal;
		}
		const internalAmount = (this.state.serviceInternalParts || []).reduce(
			(sum, p) => sum + Number(p.qty || 0) * Number(p.unit_price || 0),
			0
		);
		const externalCost = Math.max(Number(this.state.serviceExternalCost || 0), 0);
		const totalPartsCost = Number((internalAmount + externalCost).toFixed(2));
		const margin = Number((finalTotal - totalPartsCost).toFixed(2));
		const rule = this.getActiveCommissionRule();
		const isMargin = this.isMarginCommissionRule(rule);
		const pct = Number(rule?.percentage || 0);
		const commEst = isMargin
			? Number((Math.max(margin, 0) * (pct / 100)).toFixed(2))
			: Number((finalTotal * (pct / 100)).toFixed(2));
		const commLine = isMargin
			? `<div style="color:#5b21b6;font-weight:700;">Comisión técnico (${pct}% sobre margen): $${commEst.toFixed(2)}</div>`
			: `<div class="text-warning" style="font-weight:600;">Tip: selecciona "Servicio Técnico 50% (Margen)" arriba para calcular comisión sobre el margen neto.</div>`;
		box.html(`
			<div><strong>Cobrado al cliente:</strong> $${Number(finalTotal).toFixed(2)}</div>
			<div><strong>Repuestos / inversión:</strong> -$${totalPartsCost.toFixed(2)} <span class="text-muted">(Tienda: $${internalAmount.toFixed(2)} · Externo: $${externalCost.toFixed(2)})</span></div>
			<div style="font-weight:700;color:${margin >= 0 ? "#0f766e" : "#dc2626"};">Margen neto: $${margin.toFixed(2)}</div>
			${commLine}
			<div class="text-muted mt-1" style="font-size:11px;">📄 En la factura del cliente solo saldrá el servicio completo ($${Number(finalTotal).toFixed(2)}).</div>
		`);
	}

	refreshCoSellerOptions() {
		const boot = this.state.bootstrap || {};
		const raw = (Array.isArray(boot.co_seller_options) && boot.co_seller_options.length)
			? boot.co_seller_options
			: (Array.isArray(boot.seller_options) ? boot.seller_options : []);
		const primaryLower = (this.state.selectedSellerUser || boot.current_user || "").trim().toLowerCase();
		const filtered = raw.filter((s) => (s.user || "").trim().toLowerCase() !== primaryLower);
		const sel = this.wrapper.find("#cima-co-seller-select");
		const prev = (this.state.coSellerUser || "").trim();
		const optsHtml = `<option value="">-- Seleccionar segundo vendedor --</option>` + filtered
			.map((s) => {
				const u = s.user || "";
				const fn = s.fullname || u;
				return `<option value="${frappe.utils.escape_html(u)}">${frappe.utils.escape_html(fn)}</option>`;
			})
			.join("");
		sel.html(optsHtml);
		if (prev && filtered.some((s) => (s.user || "").toLowerCase() === prev.toLowerCase())) {
			sel.val(prev);
		} else {
			this.state.coSellerUser = "";
			sel.val("");
		}
		this.wrapper.find("#cima-shared-seller-box").toggle(filtered.length > 0);
	}

	formatBs(amount) {
		return `Bs. ${Number(amount || 0).toLocaleString("es-VE", {
			minimumFractionDigits: 2,
			maximumFractionDigits: 2,
		})}`;
	}

	loadCustomers(query) {
		const seq = ++this._customerSeq;
		frappe.call({
			method: "cima_ve.api.seller_pos.search_customers",
			args: { query: query || "", limit: 25 },
			callback: (r) => {
				if (seq !== this._customerSeq) return;
				const rows = r.message || [];
				const options =
					`<option value="">-- Seleccionar cliente --</option>` +
					rows
						.map((c) => {
							const rif = c.ve_rif_cedula || c.tax_id || "Sin RIF";
							const em = c.email_id || "";
							const ph = c.mobile_no || "";
							return `<option value="${frappe.utils.escape_html(c.name)}" data-email="${frappe.utils.escape_html(em)}" data-phone="${frappe.utils.escape_html(ph)}">${frappe.utils.escape_html(c.customer_name)} (${frappe.utils.escape_html(rif)})</option>`;
						})
						.join("");
				const select = this.wrapper.find("#cima-customer-select");
				select.html(options);
				if (this.state.selectedCustomer) {
					select.val(this.state.selectedCustomer);
					const selectedOpt = select.find("option:selected");
					const optEmail = selectedOpt.attr("data-email") || "";
					const optPhone = selectedOpt.attr("data-phone") || "";
					if (optEmail && !this.wrapper.find("#cima-customer-email").val()) {
						this.wrapper.find("#cima-customer-email").val(optEmail);
					}
					if (optPhone && !this.wrapper.find("#cima-customer-phone").val()) {
						this.wrapper.find("#cima-customer-phone").val(optPhone);
					}
				}
			},
		});
	}

	loadInventory(force = false) {
		if (!this._inventoryReady) return;
		const isInvoice = this.state.activeTab === "facturar";
		const args = {
			query: (this.wrapper.find(isInvoice ? "#cima-invoice-item-search" : "#cima-inv-search").val() || "").trim(),
			price_list: this.state.priceList,
			warehouse: this.state.warehouse,
			limit: 80,
		};
		const key = JSON.stringify(args);
		if (force) this._inventoryCache = null;
		if (this._inventoryCache?.key === key && Date.now() - this._inventoryCache.time < 15000) {
			this._inventoryRequest = null;
			this.showInventory(this._inventoryCache.items);
			return;
		}
		if (force || this._inventoryRequest?.key !== key || this._inventoryRequest.tab !== this.state.activeTab) {
			this.state.inventoryItems = [];
			this.wrapper.find(isInvoice ? "#cima-invoice-item-results" : "#cima-inv-table-body").html(
				isInvoice ? `<div class="text-muted p-3">Cargando productos...</div>` : `<tr><td colspan="6" class="text-muted text-center">Cargando productos...</td></tr>`
			);
		}
		if (!force && this._inventoryRequest?.key === key) {
			this._inventoryRequest.tab = this.state.activeTab;
			return;
		}
		const request = { key, tab: this.state.activeTab };
		this._inventoryRequest = request;
		frappe.call({
			method: "cima_ve.api.seller_pos.search_inventory_and_prices",
			args,
			callback: (r) => {
				if (this._inventoryRequest !== request) return;
				this._inventoryRequest = null;
				const items = r.message || [];
				this._inventoryCache = { key, items, time: Date.now() };
				this.showInventory(items);
			},
			error: () => {
				if (this._inventoryRequest !== request) return;
				this._inventoryRequest = null;
				this.showInventory([]);
			},
		});
	}

	showInventory(items) {
		this.state.inventoryItems = items;
		if (this.state.activeTab === "facturar") this.renderInvoiceProductList();
		else this.renderInventoryTable();
	}

	stockBadge(qty) {
		const n = Number(qty || 0);
		if (n <= 0) return `<span class="cima-stock-badge cima-stock-empty">Sin stock (0)</span>`;
		if (n <= 5) return `<span class="cima-stock-badge cima-stock-low">Stock bajo (${n})</span>`;
		return `<span class="cima-stock-badge cima-stock-ok">Disponible: ${n}</span>`;
	}

	renderInvoiceProductList() {
		const container = this.wrapper.find("#cima-invoice-item-results");
		if (!this.state.inventoryItems.length) {
			container.html(`<div class="text-muted text-center p-4">No se encontraron productos.</div>`);
			return;
		}
		const html = this.state.inventoryItems
			.map((item) => {
				const price = Number(item.price || 0).toFixed(2);
				const codeEsc = frappe.utils.escape_html(item.item_code);
				return `
					<div class="cima-product-row">
						<div>
							<div><strong>${frappe.utils.escape_html(item.item_name)}</strong></div>
							<div class="text-muted small">
								${codeEsc} · ${this.stockBadge(item.stock_qty)}
							</div>
						</div>
						<div class="text-right">
							<div class="font-weight-bold mb-1">${frappe.utils.escape_html(item.currency || "USD")} ${price}</div>
							<div class="d-flex justify-content-end" style="gap: 6px;">
								<button type="button" class="btn btn-xs btn-default" data-add-custom-price="${codeEsc}" title="Agregar con precio personalizado">
									Precio
								</button>
								<button type="button" class="btn btn-xs btn-primary" data-add-item="${codeEsc}">
									+ Agregar
								</button>
							</div>
						</div>
					</div>
				`;
			})
			.join("");
		container.html(html);
	}

	renderInventoryTable() {
		const tbody = this.wrapper.find("#cima-inv-table-body");
		if (!this.state.inventoryItems.length) {
			tbody.html(`<tr><td colspan="6" class="text-center text-muted">Sin resultados para esa búsqueda.</td></tr>`);
			return;
		}
		const html = this.state.inventoryItems
			.map((item) => {
				const price = Number(item.price || 0).toFixed(2);
				return `
					<tr>
						<td><code>${frappe.utils.escape_html(item.item_code)}</code></td>
						<td><strong>${frappe.utils.escape_html(item.item_name)}</strong></td>
						<td>${frappe.utils.escape_html(item.item_group || "-")}</td>
						<td class="text-right">${this.stockBadge(item.stock_qty)}</td>
						<td class="text-right"><strong>${frappe.utils.escape_html(item.currency || "USD")} ${price}</strong></td>
						<td class="text-center">
							<button type="button" class="btn btn-xs btn-success" data-add-item="${frappe.utils.escape_html(item.item_code)}">
								Facturar
							</button>
						</td>
					</tr>
				`;
			})
			.join("");
		tbody.html(html);
	}

	addItemToCart(item) {
		const existing = this.state.cart.find((c) => c.item_code === item.item_code);
		if (existing) {
			existing.qty += 1;
		} else {
			this.state.cart.push({
				item_code: item.item_code,
				item_name: item.item_name,
				qty: 1,
				price_list_rate: Number(item.price || 0),
				discount_percentage: 0,
				discount_amount: 0,
				rate: Number(item.price || 0),
				is_custom_price: false,
				currency: item.currency || "USD",
			});
		}
		const isTechServiceItem = String(item.item_group || "").toLowerCase().includes("servicio")
			|| String(item.item_code || "").toUpperCase().startsWith("SERV-");
		if (isTechServiceItem) {
			const rules = this.state.bootstrap?.commission_rules || [];
			const techRule = rules.find((r) => this.isMarginCommissionRule(r));
			if (techRule && (this.state.salesChannel === "Detal" || !this.state.commissionOption)) {
				this.state.commissionOption = techRule.label;
				this.state.salesChannel = techRule.channel;
				this.wrapper.find("#cima-sales-channel").val(techRule.label);
			}
			if (!this.state.servicePartsEnabled) {
				this.state.servicePartsEnabled = true;
				this.wrapper.find("#cima-enable-service-parts").prop("checked", true);
				this.wrapper.find("#cima-service-parts-fields").show();
				this.searchServiceParts(this.wrapper.find("#cima-tech-part-search").val() || "");
			}
		}
		this.renderCart();
		this.refreshCartPricing();
	}

	updateCartQty(code, delta) {
		const row = this.state.cart.find((c) => c.item_code === code);
		if (!row) return;
		row.qty = Math.max(1, row.qty + delta);
		this.renderCart();
		this.refreshCartPricing();
	}

	setCartQty(code, qty, opts = {}) {
		const row = this.state.cart.find((c) => c.item_code === code);
		if (!row) return;
		row.qty = Math.max(0.01, qty);
		if (opts.skipRender) {
			this.updateRowSubtotalDom(row);
			this.updateSummaryFromCart();
		} else {
			this.renderCart();
		}
		if (opts.debouncePricing) {
			clearTimeout(this._pricingTimer);
			this._pricingTimer = setTimeout(() => {
				this.refreshCartPricing();
			}, 280);
		} else {
			clearTimeout(this._pricingTimer);
			this.refreshCartPricing();
		}
	}

	formatRowPriceHtml(row) {
		const rate = Number(row.rate || 0);
		const listRate = Number(row.price_list_rate || rate);
		const discPct = Number(row.discount_percentage || 0);
		const hasDiscount = discPct > 0 || (listRate > 0 && rate < listRate - 0.0001);
		if (hasDiscount) {
			const pctText = discPct > 0
				? `-${discPct.toFixed(discPct % 1 === 0 ? 0 : 1)}%`
				: `-$${(listRate - rate).toFixed(2)}`;
			return `<del class="text-muted">${listRate.toFixed(2)}</del> <strong>${rate.toFixed(2)}</strong> c/u <span class="cima-discount-badge">${pctText}</span>`;
		}
		return `${rate.toFixed(2)} c/u`;
	}

	updateRowSubtotalDom(row) {
		const codeEsc = CSS.escape ? CSS.escape(row.item_code) : row.item_code;
		const sub = (row.qty * row.rate).toFixed(2);
		this.wrapper.find(`[data-item-subtotal="${codeEsc}"]`).text(sub);
		this.wrapper.find(`[data-item-price="${codeEsc}"]`).html(this.formatRowPriceHtml(row));
	}

	refreshCartPricing() {
		if (!this.state.cart.length) return;
		const seq = ++this._pricingSeq;
		frappe.call({
			method: "cima_ve.api.seller_pos.preview_cart_pricing",
			args: {
				items: JSON.stringify(this.state.cart),
				customer: this.state.selectedCustomer || "",
				price_list: this.state.priceList || "",
				warehouse: this.state.warehouse || "",
				apply_igtf: 0,
			},
			callback: (r) => {
				if (seq !== this._pricingSeq || !r.message) return;
				const priced = r.message.items || [];
				for (const p of priced) {
					const local = this.state.cart.find((c) => c.item_code === p.item_code);
					if (local) {
						local.price_list_rate = Number(p.price_list_rate ?? p.rate ?? local.rate);
						if (!local.is_custom_price) {
							local.discount_percentage = Number(p.discount_percentage || 0);
							local.discount_amount = Number(p.discount_amount || 0);
							local.rate = Number(p.rate ?? local.rate);
						} else {
							const orig = Number(local.price_list_rate || 0);
							const cur = Number(local.rate || 0);
							if (orig > 0 && cur < orig - 0.0001) {
								local.discount_amount = Number((orig - cur).toFixed(4));
								local.discount_percentage = Number((((orig - cur) / orig) * 100).toFixed(2));
							} else {
								local.discount_amount = 0;
								local.discount_percentage = 0;
							}
						}
					}
				}
				const isEditingQty = $(document.activeElement).is("[data-qty-input]");
				if (isEditingQty) {
					for (const row of this.state.cart) {
						this.updateRowSubtotalDom(row);
					}
					this.updateSummaryFromCart();
				} else {
					this.renderCart();
				}
			},
		});
	}

	updateSummaryFromCart(summaryOverride = null) {
		if (summaryOverride) {
			this.renderSummary(Number(summaryOverride.taxable_base || 0));
			return;
		}
		const base = this.state.cart.reduce((acc, r) => acc + r.qty * r.rate, 0);
		this.renderSummary(base);
	}

	renderCart(summaryOverride = null) {
		const container = this.wrapper.find("#cima-cart-items");
		const emitBtn = this.wrapper.find("#cima-btn-emit");

		if (!this.state.cart.length) {
			container.html(`<div class="text-muted text-center p-4">Agrega productos desde la izquierda para comenzar.</div>`);
			this.renderSummary(0);
			emitBtn.prop("disabled", true);
			this.wrapper.find("#cima-btn-quote").prop("disabled", true);
			return;
		}

		const rowsHtml = this.state.cart
			.map((row) => {
				const sub = (row.qty * row.rate).toFixed(2);
				const codeEsc = frappe.utils.escape_html(row.item_code);
				return `
					<div class="cima-product-row">
						<div>
							<div><strong>${frappe.utils.escape_html(row.item_name)}</strong></div>
							<div class="text-muted small" data-item-price="${codeEsc}">${this.formatRowPriceHtml(row)}</div>
						</div>
						<div class="d-flex align-items-center" style="gap: 6px;">
							<button type="button" class="btn btn-xs btn-default cima-btn-edit-price" data-edit-price="${codeEsc}" title="Cambiar precio">Precio</button>
							<button type="button" class="btn btn-xs btn-default" data-item-code="${codeEsc}" data-qty-delta="-1">-</button>
							<input type="number" class="form-control input-sm cima-qty-input" data-qty-input="${codeEsc}" value="${row.qty}" min="1" step="1" />
							<button type="button" class="btn btn-xs btn-default" data-item-code="${codeEsc}" data-qty-delta="1">+</button>
							<span class="ml-2 font-weight-bold" data-item-subtotal="${codeEsc}">${sub}</span>
							<button type="button" class="btn btn-xs btn-danger" data-remove-item="${codeEsc}">×</button>
						</div>
					</div>
				`;
			})
			.join("");
		container.html(`<div class="cima-product-list">${rowsHtml}</div>`);

		this.updateSummaryFromCart(summaryOverride);

		this.updateEmitButtonState();
	}

	computeGlobalDiscounts(base) {
		const subtotal = Math.max(Number(base || 0), 0);
		const boot = this.state.bootstrap || {};
		const autoEnabled = boot.auto_discount_enabled !== false && this.state.applyAutoDiscount !== false;
		const tiers = Array.isArray(boot.auto_discount_tiers) && boot.auto_discount_tiers.length
			? boot.auto_discount_tiers
			: [
				{ label: "Compra < $100", min_amount: 0, max_amount: 99.99, discount_percentage: 0 },
				{ label: "Compra $500 - $1,000", min_amount: 500, max_amount: 1000, discount_percentage: 4.76 },
				{ label: "Compra > $1,000", min_amount: 1000.01, max_amount: null, discount_percentage: 9.09 },
			];

		let autoPct = 0;
		let autoLabel = "";
		let autoAmount = 0;
		if (autoEnabled && subtotal > 0) {
			const matches = tiers.filter((t) => {
				const minAmt = Number(t.min_amount || 0);
				const maxAmt = t.max_amount === null || t.max_amount === undefined || t.max_amount === "" ? null : Number(t.max_amount);
				if (subtotal + 1e-9 < minAmt) return false;
				if (maxAmt !== null && subtotal - 1e-9 > maxAmt) return false;
				return true;
			});
			if (matches.length) {
				matches.sort((a, b) => Number(b.discount_percentage || 0) - Number(a.discount_percentage || 0));
				const best = matches[0];
				const pct = Number(best.discount_percentage || 0);
				if (pct > 0) {
					autoPct = Number(pct.toFixed(2));
					autoLabel = best.label || "";
					autoAmount = Number((subtotal * (autoPct / 100)).toFixed(2));
				}
			}
		}

		const afterAuto = Math.max(Number((subtotal - autoAmount).toFixed(2)), 0);
		let manualPct = 0;
		let manualAmount = 0;
		if (this.state.manualDiscountEnabled && afterAuto > 0) {
			manualPct = Math.min(Math.max(Number(this.state.manualDiscountPct || 0), 0), 100);
			manualPct = Number(manualPct.toFixed(2));
			if (manualPct > 0) {
				manualAmount = Number((afterAuto * (manualPct / 100)).toFixed(2));
			}
		}

		const totalDiscount = Math.min(subtotal, Number((autoAmount + manualAmount).toFixed(2)));
		const finalTotal = Math.max(Number((subtotal - totalDiscount).toFixed(2)), 0);
		return {
			subtotal,
			autoPct,
			autoLabel,
			autoAmount,
			manualPct,
			manualAmount,
			totalDiscount,
			finalTotal,
		};
	}

	renderSummary(base) {
		const d = this.computeGlobalDiscounts(base);
		const isVip = Boolean(this.state.isPreventaVip);
		const bsRate = this.getBsRate();
		const totalBs = !isVip && bsRate > 0 ? Number((d.finalTotal * bsRate).toFixed(2)) : 0;
		const autoLine = d.autoAmount > 0
			? `<div class="cima-summary-line cima-text-warn"><span>Descuento automático (${d.autoPct}% · ${frappe.utils.escape_html(d.autoLabel)}):</span><strong>-${d.autoAmount.toFixed(2)}</strong></div>`
			: "";
		const manualLine = d.manualAmount > 0
			? `<div class="cima-summary-line cima-text-warn"><span>Descuento manual (${d.manualPct}%):</span><strong>-${d.manualAmount.toFixed(2)}</strong></div>`
			: "";
		let extraLines = "";
		if (isVip) {
			const dep40 = Number((d.finalTotal * 0.4).toFixed(2));
			const bal60 = Number(Math.max(d.finalTotal - dep40, 0).toFixed(2));
			extraLines = `
				<div class="cima-summary-line" style="margin-top:6px;padding:6px 8px;background:#fef3c7;border:1px solid #f59e0b;border-radius:6px;color:#92400e;font-weight:700;">
					<span>Anticipo 40% hoy (USD):</span><strong>$${dep40.toFixed(2)}</strong>
				</div>
				<div class="cima-summary-line" style="margin-top:3px;color:#334155;">
					<span>Saldo 60% al arribo (USD):</span><strong>$${bal60.toFixed(2)}</strong>
				</div>
				<div class="small text-muted text-right" style="margin-top:2px;">Exclusivo Divisas (USD) · No aplica Bs / BCV</div>
			`;
		} else if (bsRate > 0) {
			extraLines = `<div class="cima-summary-line cima-text-accent" style="font-weight:700;margin-top:4px;"><span>TOTAL (Bs.):</span><strong>${this.formatBs(totalBs)}</strong></div>
			   <div class="small text-muted text-right">Tasa: Bs. ${bsRate.toFixed(2)} / USD</div>`;
		}
		this.wrapper.find("#cima-tax-summary").html(`
			<div class="cima-summary-line"><span>Subtotal:</span><strong>${d.subtotal.toFixed(2)}</strong></div>
			${autoLine}
			${manualLine}
			<div class="cima-summary-total"><span>${isVip ? "TOTAL RESERVA (USD):" : "TOTAL:"}</span><span>${d.finalTotal.toFixed(2)}</span></div>
			${extraLines}
		`);
		this.updateServiceMarginPreview(d.finalTotal);
	}

	openCustomPriceDialog(code) {
		const row = this.state.cart.find((c) => c.item_code === code);
		if (!row) return;
		const origPrice = Number(row.price_list_rate || row.rate || 0);
		const curPrice = Number(row.rate || 0);
		const currency = row.currency || "USD";

		const d = new frappe.ui.Dialog({
			title: `Precio Personalizado — ${row.item_name || row.item_code}`,
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "info_html",
					options: `<div class="mb-2 text-muted small">Precio original de lista: <strong>${frappe.utils.escape_html(currency)} ${origPrice.toFixed(2)}</strong></div>`,
				},
				{
					label: `Nuevo precio unitario (${currency})`,
					fieldname: "custom_rate",
					fieldtype: "Float",
					reqd: 1,
					default: curPrice,
				},
				{
					fieldtype: "HTML",
					fieldname: "preview_html",
					options: `<div class="cima-custom-price-preview small"></div>`,
				},
			],
			primary_action_label: "Aplicar Precio",
			primary_action: (values) => {
				const newRate = Number(values.custom_rate);
				if (isNaN(newRate) || newRate < 0) {
					frappe.msgprint("Ingresa un precio válido mayor o igual a 0.");
					return;
				}
				row.rate = Number(newRate.toFixed(4));
				row.is_custom_price = true;
				if (origPrice > 0 && row.rate < origPrice - 0.0001) {
					row.discount_amount = Number((origPrice - row.rate).toFixed(4));
					row.discount_percentage = Number((((origPrice - row.rate) / origPrice) * 100).toFixed(2));
				} else {
					row.discount_amount = 0;
					row.discount_percentage = 0;
				}
				d.hide();
				this.renderCart();
				this.refreshCartPricing();
			},
			secondary_action_label: row.is_custom_price ? "Restaurar precio original" : undefined,
			secondary_action: () => {
				row.is_custom_price = false;
				row.rate = origPrice;
				row.discount_amount = 0;
				row.discount_percentage = 0;
				d.hide();
				this.renderCart();
				this.refreshCartPricing();
			},
		});

		const updatePreview = () => {
			const val = parseFloat(d.get_value("custom_rate"));
			const box = d.$wrapper.find(".cima-custom-price-preview");
			if (isNaN(val) || val < 0) {
				box.html(`<span class="text-danger">Ingresa un monto válido.</span>`);
				return;
			}
			if (origPrice > 0 && val < origPrice - 0.0001) {
				const diff = origPrice - val;
				const pct = (diff / origPrice) * 100;
				box.html(`<span class="cima-discount-badge">Descuento: -${currency} ${diff.toFixed(2)} (-${pct.toFixed(pct % 1 === 0 ? 0 : 1)}%)</span>`);
			} else if (origPrice > 0 && val > origPrice + 0.0001) {
				box.html(`<span class="text-muted">Precio personalizado (+${currency} ${(val - origPrice).toFixed(2)} sobre lista)</span>`);
			} else {
				box.html(`<span class="text-muted">Igual al precio original de lista.</span>`);
			}
		};

		d.show();
		updatePreview();
		const inputEl = d.$wrapper.find("input[data-fieldname='custom_rate']");
		inputEl.on("input change", updatePreview);
		setTimeout(() => inputEl.focus().select(), 80);
	}

	openNewCustomerDialog() {
		const d = new frappe.ui.Dialog({
			title: "Nuevo Cliente Rápido",
			fields: [
				{ label: "Nombre / Razón Social", fieldname: "customer_name", fieldtype: "Data", reqd: 1 },
				{ label: "Cédula o RIF", fieldname: "rif_cedula", fieldtype: "Data", reqd: 1, description: "Ej: V-12345678 o J-12345678-9" },
				{ label: "Correo Electrónico", fieldname: "email", fieldtype: "Data", reqd: 1, description: "Obligatorio para enviar la Nota de Entrega" },
				{
					label: "Teléfono WhatsApp",
					fieldname: "mobile_no",
					fieldtype: "Data",
					reqd: 1,
					description: "Obligatorio para enviar Nota de Entrega y recordatorios (Ej: 04141234567 o +584141234567)",
				},
				{
					label: "Tipo de Contribuyente",
					fieldname: "taxpayer_type",
					fieldtype: "Select",
					options: "No Contribuyente\nOrdinario\nEspecial\nFormal",
					default: "No Contribuyente",
				},
			],
			primary_action_label: "Guardar Cliente",
			primary_action: (values) => {
				const rawPhone = String(values.mobile_no || "").trim();
				if (rawPhone.replace(/\D+/g, "").length < 10) {
					frappe.msgprint("Ingresa un número de WhatsApp válido (ej: 04141234567 o +584141234567).");
					return;
				}
				frappe.call({
					method: "cima_ve.api.seller_pos.quick_create_customer",
					args: values,
					callback: (r) => {
						if (r.message) {
							this.state.selectedCustomer = r.message.name;
							this.wrapper.find("#cima-customer-email").val(r.message.email_id || values.email || "");
							this.wrapper.find("#cima-customer-phone").val(r.message.mobile_no || values.mobile_no || "");
							this.loadCustomers("");
							this.renderCart();
							if (this.state.isPreventaVip) {
								this.checkVipEligibility();
							}
							d.hide();
							frappe.show_alert({ message: "Cliente creado", indicator: "green" });
						}
					},
				});
			},
		});
		d.show();
	}

	submitQuickInvoice() {
		if (!this.state.selectedCustomer || !this.state.cart.length) {
			frappe.msgprint("Selecciona un cliente y al menos un producto.");
			return;
		}
		const customerEmail = (this.wrapper.find("#cima-customer-email").val() || "").trim();
		if (!customerEmail || !customerEmail.includes("@")) {
			frappe.msgprint("El correo electrónico del cliente es obligatorio para emitir la Nota de Entrega.");
			this.wrapper.find("#cima-customer-email").focus();
			return;
		}
		const customerPhone = (this.wrapper.find("#cima-customer-phone").val() || "").trim();
		const isInternalCustomer = String(this.state.selectedCustomer || "").toLowerCase().includes("consumo interno");
		const phoneDigits = customerPhone.replace(/\D+/g, "");
		if (!isInternalCustomer && phoneDigits.length < 10) {
			frappe.msgprint("El teléfono WhatsApp del cliente es obligatorio (ej. 04141234567) para enviar la Nota de Entrega y recordatorios de vencimiento.");
			this.wrapper.find("#cima-customer-phone").focus();
			return;
		}
		if (customerPhone && phoneDigits.length < 10) {
			frappe.msgprint("Ingresa un número de teléfono WhatsApp válido (ej. 04141234567 o +584141234567).");
			this.wrapper.find("#cima-customer-phone").focus();
			return;
		}
		const dueDate = (this.state.dueDate || this.wrapper.find("#cima-due-date").val() || "").trim();
		if (!dueDate) {
			frappe.msgprint("Debes indicar la Fecha de Vencimiento de la Nota de Entrega.");
			this.wrapper.find("#cima-due-date").focus();
			return;
		}
		if (this.requiresSellerSelection() && !this.state.selectedSellerUser) {
			frappe.msgprint("Selecciona el vendedor que realiza esta venta antes de emitir la Nota de Entrega.");
			this.wrapper.find("#cima-seller-select").focus();
			return;
		}
		if (this.state.sharedSaleEnabled) {
			const coSeller = (this.state.coSellerUser || this.wrapper.find("#cima-co-seller-select").val() || "").trim();
			if (!coSeller) {
				frappe.msgprint("Selecciona el segundo vendedor para esta venta compartida (o desmarca la casilla).");
				this.wrapper.find("#cima-co-seller-select").focus();
				return;
			}
			this.state.coSellerUser = coSeller;
		}
		if (this.state.servicePartsEnabled) {
			const extCost = Number(this.state.serviceExternalCost || 0);
			const extDetail = (this.state.serviceExternalDetail || this.wrapper.find("#cima-tech-ext-detail").val() || "").trim();
			if (extCost > 0 && !extDetail) {
				frappe.msgprint("Indica una descripción breve del repuesto / proveedor externo (ej. Pantalla Samsung A15 - Proveedor X).");
				this.wrapper.find("#cima-tech-ext-detail").focus();
				return;
			}
			this.state.serviceExternalDetail = extDetail;
		}
		this.state.dueDate = dueDate;
		const btn = this.wrapper.find("#cima-btn-emit");
		btn.prop("disabled", true).text("Emitiendo Nota de Entrega...");

		const submitArgs = {
			customer: this.state.selectedCustomer,
			customer_email: customerEmail,
			customer_phone: customerPhone,
			items: JSON.stringify(this.state.cart),
			price_list: this.state.priceList,
			warehouse: this.state.warehouse,
			sales_channel: this.state.salesChannel,
			commission_option: this.state.commissionOption || this.state.salesChannel,
			fecha_vencimiento: dueDate,
			apply_auto_discount: this.state.applyAutoDiscount ? 1 : 0,
			manual_discount_enabled: this.state.manualDiscountEnabled ? 1 : 0,
			manual_discount_percentage: this.state.manualDiscountEnabled ? Number(this.state.manualDiscountPct || 0) : 0,
			client_package: this.state.clientPackageDraft ? 1 : 0,
		};
		if (this.state.servicePartsEnabled) {
			if ((this.state.serviceInternalParts || []).length) {
				submitArgs.service_internal_parts = JSON.stringify(
					this.state.serviceInternalParts.map((p) => ({ item_code: p.item_code, qty: Number(p.qty || 1) }))
				);
			}
			if (Number(this.state.serviceExternalCost || 0) > 0) {
				submitArgs.service_external_cost = Number(this.state.serviceExternalCost || 0);
				submitArgs.service_external_detail = this.state.serviceExternalDetail || "";
			}
		}
		if (this.canSelectSeller() && this.state.selectedSellerUser) {
			submitArgs.seller_user = this.state.selectedSellerUser;
			if (this.state.selectedSalesPerson) {
				submitArgs.sales_person = this.state.selectedSalesPerson;
			}
		}
		if (this.state.sharedSaleEnabled && this.state.coSellerUser) {
			submitArgs.co_seller_user = this.state.coSellerUser;
			submitArgs.primary_seller_pct = Number(this.state.primarySellerPct || 50);
		}

		frappe.call({
			method: "cima_ve.api.delivery_notes.create_quick_delivery_note",
			args: submitArgs,
			callback: (r) => {
				btn.text("EMITIR NOTA DE ENTREGA");
				if (r.message) {
					const defaultAuto = this.state.bootstrap?.auto_discount_enabled !== false;
					this.state.lastInvoiceResult = r.message;
					this.state.lastQuotationResult = null;
					this.state.cart = [];
					this.state.clientPackageDraft = false;
					this.state.dueDate = "";
					this.wrapper.find("#cima-due-date").val("");
					this.state.applyAutoDiscount = defaultAuto;
					this.wrapper.find("#cima-apply-auto-discount").prop("checked", defaultAuto);
					this.state.manualDiscountEnabled = false;
					this.state.manualDiscountPct = 0;
					this.wrapper.find("#cima-enable-discount").prop("checked", false);
					this.wrapper.find("#cima-discount-pct").val("0");
					this.wrapper.find("#cima-manual-discount-box").hide();
					this.resetSharedSaleControls();
					this.resetServicePartsControls();
					if (this.requiresSellerSelection()) {
						this.state.selectedSellerUser = "";
						this.state.selectedSalesPerson = "";
						this.wrapper.find("#cima-seller-select").val("");
						this.wrapper.find("#cima-logged-seller-badge").html(
							`<span style="color:#b45309;font-weight:600;">Selecciona el vendedor antes de emitir</span>`
						);
						this.refreshCoSellerOptions();
					}
					this.renderCart();
					this.renderResultBanner();
					this.loadInventory(true);
				}
			},
			error: () => {
				btn.prop("disabled", false).text("EMITIR NOTA DE ENTREGA");
			},
		});
	}

	submitQuickQuotation() {
		if (!this.state.selectedCustomer || !this.state.cart.length) {
			frappe.msgprint("Selecciona un cliente y al menos un producto para cotizar.");
			return;
		}
		if (this.requiresSellerSelection() && !this.state.selectedSellerUser) {
			frappe.msgprint("Selecciona el vendedor antes de crear la cotización.");
			this.wrapper.find("#cima-seller-select").focus();
			return;
		}
		if (this.state.sharedSaleEnabled) {
			const coSeller = (this.state.coSellerUser || this.wrapper.find("#cima-co-seller-select").val() || "").trim();
			if (!coSeller) {
				frappe.msgprint("Selecciona el segundo vendedor para esta cotización compartida (o desmarca la casilla).");
				this.wrapper.find("#cima-co-seller-select").focus();
				return;
			}
			this.state.coSellerUser = coSeller;
		}

		const btn = this.wrapper.find("#cima-btn-quote");
		const isVip = Boolean(this.state.isPreventaVip);
		btn.prop("disabled", true).text(isVip ? "Guardando Reserva Preventa VIP..." : "Guardando Cotización...");

		const submitArgs = {
			customer: this.state.selectedCustomer,
			items: JSON.stringify(this.state.cart),
			price_list: this.state.priceList,
			warehouse: this.state.warehouse,
			sales_channel: this.state.salesChannel,
			commission_option: this.state.commissionOption || this.state.salesChannel,
			valid_till: (this.state.dueDate || this.wrapper.find("#cima-due-date").val() || "").trim(),
			apply_auto_discount: this.state.applyAutoDiscount ? 1 : 0,
			manual_discount_enabled: this.state.manualDiscountEnabled ? 1 : 0,
			manual_discount_percentage: this.state.manualDiscountEnabled ? Number(this.state.manualDiscountPct || 0) : 0,
			is_preventa_vip: isVip ? 1 : 0,
			deposit_pct: 40,
			vip_exception_note: (this.state.vipExceptionNote || this.wrapper.find("#cima-vip-exception-note").val() || "").trim(),
		};
		if (this.canSelectSeller() && this.state.selectedSellerUser) {
			submitArgs.seller_user = this.state.selectedSellerUser;
		}
		if (this.state.sharedSaleEnabled && this.state.coSellerUser) {
			submitArgs.co_seller_user = this.state.coSellerUser;
			submitArgs.primary_seller_pct = Number(this.state.primarySellerPct || 50);
		}

		frappe.call({
			method: "cima_ve.api.quotations.create_quick_quotation",
			args: submitArgs,
			callback: (r) => {
				this.updateQuoteButtonLabel();
				if (r.message) {
					const qRes = r.message;
					const defaultAuto = this.state.bootstrap?.auto_discount_enabled !== false;
					this.state.lastInvoiceResult = null;
					this.state.lastQuotationResult = qRes;
					this.state.cart = [];
					this.state.clientPackageDraft = false;
					this.state.dueDate = "";
					this.wrapper.find("#cima-due-date").val("");
					this.state.applyAutoDiscount = defaultAuto;
					this.wrapper.find("#cima-apply-auto-discount").prop("checked", defaultAuto);
					this.state.manualDiscountEnabled = false;
					this.state.manualDiscountPct = 0;
					this.wrapper.find("#cima-enable-discount").prop("checked", false);
					this.wrapper.find("#cima-discount-pct").val("0");
					this.wrapper.find("#cima-manual-discount-box").hide();
					this.resetSharedSaleControls();
					this.resetPreventaVipControls();
					this.renderCart();
					this.renderResultBanner();
					const docTitle = qRes.is_preventa_vip
						? `Reserva Preventa VIP — ${qRes.quotation}`
						: `Cotización — ${qRes.quotation}`;
					const docFilename = qRes.is_preventa_vip
						? `Reserva_Preventa_VIP_${qRes.quotation}.pdf`
						: `Cotizacion_${qRes.quotation}.pdf`;
					frappe.show_alert({
						message: qRes.is_preventa_vip
							? `Reserva Preventa VIP ${qRes.quotation} guardada (Anticipo 40%: $${Number(qRes.deposit_required_usd || 0).toFixed(2)} USD)`
							: `Cotización ${qRes.quotation} guardada (Sin descontar inventario)`,
						indicator: qRes.is_preventa_vip ? "orange" : "blue",
					});
					if (window.CimaViewer && qRes.html) {
						window.CimaViewer.openDocument({
							title: docTitle,
							html: qRes.html,
							pdfUrl: qRes.pdf_url || "",
							filename: docFilename,
						});
					}
				} else {
					this.updateEmitButtonState();
				}
			},
			error: () => {
				this.updateQuoteButtonLabel();
				this.updateEmitButtonState();
			},
		});
	}

	loadQuotations() {
		const tbody = this.wrapper.find("#cima-qtn-table-body");
		tbody.html(`<tr><td colspan="8" class="text-center text-muted">Cargando cotizaciones...</td></tr>`);
		frappe.call({
			method: "cima_ve.api.quotations.get_quick_quotations",
			args: {
				search: (this.wrapper.find("#cima-qtn-search").val() || "").trim(),
				status: (this.wrapper.find("#cima-qtn-status").val() || "").trim(),
			},
			callback: (r) => {
				this.state.quotations = (r.message && r.message.quotations) || [];
				this.renderQuotations();
			},
			error: () => {
				tbody.html(`<tr><td colspan="8" class="text-center text-danger">No se pudieron cargar las cotizaciones.</td></tr>`);
			},
		});
	}

	renderQuotations() {
		const tbody = this.wrapper.find("#cima-qtn-table-body");
		const list = this.state.quotations || [];
		if (!list.length) {
			tbody.html(`<tr><td colspan="8" class="text-center text-muted p-4">No hay cotizaciones registradas con este filtro.</td></tr>`);
			return;
		}
		const bsRate = this.getBsRate();
		const rowsHtml = list
			.map((q) => {
				const qEsc = frappe.utils.escape_html(q.name);
				const custEsc = frappe.utils.escape_html(q.customer_name || q.customer || "");
				const sellerEsc = frappe.utils.escape_html(q.seller_name || q.seller_user || "");
				const totalUsd = Number(q.grand_total || 0).toFixed(2);
				const isVip = Boolean(q.is_preventa_vip);
				const bsSub = !isVip && bsRate > 0 ? `<div class="small text-muted">${this.formatBs(Number(q.grand_total || 0) * bsRate)}</div>` : "";
				const vipSub = isVip
					? `<div class="small" style="color:#92400e;font-weight:600;">40%: $${Number(q.deposit_required_usd || 0).toFixed(2)} · Pagado: $${Number(q.deposit_paid_usd || 0).toFixed(2)}</div>`
					: "";
				const isCancelled = Number(q.docstatus) === 2 || q.status === "Cancelada";
				const isConverted = Boolean(q.converted_dn) || q.status === "Ordered";
				let badgeHtml = `<span class="indicator-pill blue">Abierta</span>`;
				if (isCancelled) {
					badgeHtml = `<span class="indicator-pill red">Cancelada</span>`;
				} else if (isConverted) {
					const dnEsc = frappe.utils.escape_html(q.converted_dn || "");
					badgeHtml = `<span class="indicator-pill green">Convertida${dnEsc ? ` (${dnEsc})` : ""}</span>`;
				} else if (isVip) {
					const depStatus = frappe.utils.escape_html(q.deposit_status || "Pendiente 40%");
					const pillColor = q.is_confirmed ? "green" : "orange";
					badgeHtml = `<span class="indicator-pill ${pillColor}">${depStatus}</span>`;
				}
				const vipCodeTag = isVip
					? `<div style="margin-top:3px;"><span style="display:inline-block;background:#fef3c7;color:#92400e;border:1px solid #f59e0b;border-radius:999px;padding:1px 7px;font-size:10px;font-weight:700;">🌟 PREVENTA VIP</span></div>`
					: "";
				const discBadge = Number(q.discount_amount || 0) > 0
					? `<div class="small text-muted">Desc: -$${Number(q.discount_amount).toFixed(2)}</div>`
					: `<div class="small text-muted">${isVip ? "Solo Divisas USD" : (q.apply_auto_discount ? "" : "Sin desc. auto")}</div>`;
				const actionsHtml = [
					`<button type="button" class="btn btn-xs btn-default" data-qtn-pdf="${qEsc}" title="Ver / Descargar / Compartir PDF">📄 PDF</button>`,
					isVip && !isCancelled && !isConverted
						? `<button type="button" class="btn btn-xs btn-warning" data-qtn-deposit="${qEsc}" title="Registrar anticipo 40% en divisas (USD)">💵 40%</button>`
						: "",
					!isCancelled && !isConverted
						? `<button type="button" class="btn btn-xs btn-success" data-qtn-convert="${qEsc}" title="Convertir a Nota de Entrega (descuenta inventario)">✅ A Nota</button>`
						: "",
					!isCancelled && !isConverted
						? `<button type="button" class="btn btn-xs btn-danger" data-qtn-cancel="${qEsc}" title="Anular cotización">✕</button>`
						: "",
				]
					.filter(Boolean)
					.join(" ");
				return `
					<tr>
						<td><code>${qEsc}</code>${vipCodeTag}</td>
						<td>
							<div>${frappe.utils.escape_html(q.transaction_date || "")}</div>
							<div class="small text-muted">Válida: ${frappe.utils.escape_html(q.valid_till || "-")}</div>
						</td>
						<td>
							<strong>${custEsc}</strong>
							<div class="small text-muted">${frappe.utils.escape_html(q.selling_price_list || "")}</div>
						</td>
						<td>${sellerEsc}</td>
						<td class="text-center">${Number(q.items_count || 0)}</td>
						<td class="text-right">
							<strong>$${totalUsd}</strong>
							${vipSub}
							${bsSub}
							${discBadge}
						</td>
						<td class="text-center">${badgeHtml}</td>
						<td class="text-center" style="white-space:nowrap;">${actionsHtml}</td>
					</tr>
				`;
			})
			.join("");
		tbody.html(rowsHtml);
	}

	openQuotationViewer(qName) {
		frappe.call({
			method: "cima_ve.api.quotations.get_quotation_document",
			args: { quotation: qName },
			freeze: true,
			freeze_message: "Preparando documento...",
			callback: (r) => {
				if (!r.message) return;
				const doc = r.message;
				const isVip = Boolean(doc.is_preventa_vip);
				const docTitle = isVip ? `Reserva Preventa VIP — ${doc.quotation}` : `Cotización — ${doc.quotation}`;
				const docFile = isVip ? `Reserva_Preventa_VIP_${doc.quotation}.pdf` : `Cotizacion_${doc.quotation}.pdf`;
				if (window.CimaViewer) {
					window.CimaViewer.openDocument({
						title: docTitle,
						html: doc.html || "",
						pdfUrl: doc.pdf_url || "",
						filename: docFile,
					});
				} else if (doc.pdf_url) {
					window.open(doc.pdf_url, "_blank");
				}
			},
		});
	}

	openRecordPreventaDepositDialog(qName) {
		const q = (this.state.quotations || []).find((row) => row.name === qName);
		if (!q) return;
		const totalUsd = Number(q.grand_total || 0);
		const reqUsd = Number(q.deposit_required_usd || (totalUsd * 0.4));
		const paidUsd = Number(q.deposit_paid_usd || 0);
		const rem40 = Math.max(Number((reqUsd - paidUsd).toFixed(2)), 0);
		const remTotal = Math.max(Number((totalUsd - paidUsd).toFixed(2)), 0);
		const defaultAmt = rem40 > 0.01 ? rem40 : remTotal;

		const d = new frappe.ui.Dialog({
			title: `💵 Registrar Anticipo Preventa VIP — ${q.name}`,
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "info",
					options: `
						<div class="alert alert-warning" style="margin-bottom:10px;">
							<div><strong>Cliente:</strong> ${frappe.utils.escape_html(q.customer_name || q.customer)}</div>
							<div><strong>Total Reserva:</strong> $${totalUsd.toFixed(2)} USD · <strong>Anticipo 40%:</strong> $${reqUsd.toFixed(2)} USD</div>
							<div><strong>Ya abonado:</strong> $${paidUsd.toFixed(2)} USD · <strong>Falta para confirmar 40%:</strong> $${rem40.toFixed(2)} USD</div>
							<div class="small mt-1"><strong>Exclusivo en Divisas (USD):</strong> Zelle, Binance Pay / USDT o Efectivo USD. Al guardar se actualizará el PDF con el sello de cupo confirmado.</div>
						</div>
					`,
				},
				{
					label: "Método de Pago (Solo Divisas USD)",
					fieldname: "payment_method",
					fieldtype: "Select",
					options: "Zelle\nBinance Pay / USDT\nEfectivo USD\nDivisas USD",
					default: "Zelle",
					reqd: 1,
				},
				{
					label: "Monto Recibido (USD)",
					fieldname: "amount_usd",
					fieldtype: "Float",
					default: defaultAmt,
					reqd: 1,
				},
				{
					label: "N° de Referencia / Comprobante",
					fieldname: "reference",
					fieldtype: "Data",
					description: "Ej: Confirmación Zelle, ID Binance Pay o N° recibo de caja",
				},
				{
					label: "Fecha del Pago",
					fieldname: "payment_date",
					fieldtype: "Date",
					default: frappe.datetime.get_today(),
					reqd: 1,
				},
				{
					label: "Observaciones (opcional)",
					fieldname: "notes",
					fieldtype: "Small Text",
				},
			],
			primary_action_label: "Registrar Anticipo USD",
			primary_action: (values) => {
				const amt = Number(values.amount_usd || 0);
				if (isNaN(amt) || amt <= 0) {
					frappe.msgprint("Ingresa un monto en USD mayor a 0.");
					return;
				}
				d.hide();
				frappe.call({
					method: "cima_ve.api.quotations.record_preventa_deposit",
					args: {
						quotation: q.name,
						amount_usd: amt,
						payment_method: values.payment_method,
						reference: (values.reference || "").trim(),
						payment_date: values.payment_date,
						notes: (values.notes || "").trim(),
					},
					freeze: true,
					freeze_message: "Registrando anticipo Preventa VIP...",
					callback: (r) => {
						if (!r.message) return;
						const res = r.message;
						frappe.show_alert({
							message: `Anticipo $${amt.toFixed(2)} USD registrado — ${res.deposit_status}`,
							indicator: res.is_confirmed ? "green" : "orange",
						});
						this.loadQuotations();
						if (window.CimaViewer && res.html) {
							window.CimaViewer.openDocument({
								title: `Reserva Preventa VIP — ${res.quotation}`,
								html: res.html,
								pdfUrl: res.pdf_url || "",
								filename: `Reserva_Preventa_VIP_${res.quotation}.pdf`,
							});
						}
					},
				});
			},
		});
		d.show();
	}

	openPreventaQuotasDialog() {
		frappe.call({
			method: "cima_ve.api.quotations.get_preventa_reserved_quotas",
			freeze: true,
			freeze_message: "Consultando cupos Preventa VIP...",
			callback: (r) => {
				const data = r.message || {};
				const items = data.items || [];
				const rowsHtml = items.length
					? items
							.map(
								(it) => `
									<tr>
										<td><code>${frappe.utils.escape_html(it.item_code)}</code></td>
										<td>${frappe.utils.escape_html(it.item_name)}</td>
										<td class="text-right" style="color:#065f46;font-weight:700;">${Number(it.confirmed_qty || 0)}</td>
										<td class="text-right" style="color:#b45309;">${Number(it.pending_qty || 0)}</td>
										<td class="text-right"><strong>${Number(it.total_reserved_qty || 0)}</strong></td>
										<td class="text-center">${Number(it.reservations_count || 0)}</td>
									</tr>
								`
							)
							.join("")
					: `<tr><td colspan="6" class="text-center text-muted p-4">Aún no hay reservas activas de Preventa VIP.</td></tr>`;

				const html = `
					<div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:8px;margin-bottom:12px;">
						<div style="background:#f8fafc;border:1px solid #cbd5e1;border-radius:8px;padding:8px 10px;">
							<div class="small text-muted">Reservas activas</div>
							<div style="font-size:18px;font-weight:800;color:#0f172a;">${Number(data.total_reservations || 0)}</div>
							<div class="small" style="color:#065f46;">${Number(data.confirmed_reservations || 0)} confirmadas · ${Number(data.pending_reservations || 0)} pend.</div>
						</div>
						<div style="background:#ecfdf5;border:1px solid #6ee7b7;border-radius:8px;padding:8px 10px;">
							<div class="small text-muted">Unidades confirmadas (40%)</div>
							<div style="font-size:18px;font-weight:800;color:#065f46;">${Number(data.confirmed_units || 0)}</div>
							<div class="small text-muted">Pendientes: ${Number(data.pending_units || 0)}</div>
						</div>
						<div style="background:#fffbeb;border:1px solid #fcd34d;border-radius:8px;padding:8px 10px;">
							<div class="small text-muted">Monto reservado (USD)</div>
							<div style="font-size:18px;font-weight:800;color:#92400e;">$${Number(data.total_reserved_usd || 0).toFixed(2)}</div>
							<div class="small" style="color:#065f46;">Anticipos: $${Number(data.total_deposits_paid_usd || 0).toFixed(2)}</div>
						</div>
					</div>
					<div class="table-responsive" style="max-height:420px;overflow-y:auto;">
						<table class="table table-bordered table-condensed" style="font-size:12.5px;">
							<thead>
								<tr>
									<th>Código</th>
									<th>Producto</th>
									<th class="text-right">Confirmado 40%</th>
									<th class="text-right">Pendiente 40%</th>
									<th class="text-right">Total Reservado</th>
									<th class="text-center">Reservas</th>
								</tr>
							</thead>
							<tbody>${rowsHtml}</tbody>
						</table>
					</div>
				`;

				const d = new frappe.ui.Dialog({
					title: "📊 Consolidado de Cupos — Preventa VIP 2027",
					size: "large",
					fields: [{ fieldtype: "HTML", fieldname: "quotas_html", options: html }],
					primary_action_label: "Cerrar",
					primary_action: () => d.hide(),
				});
				d.show();
			},
		});
	}

	openConvertQuotationDialog(qName) {
		const q = (this.state.quotations || []).find((row) => row.name === qName);
		if (!q) return;
		const defaultDue = frappe.datetime.add_days(frappe.datetime.get_today(), 7);
		const vipDepositNotice = q.is_preventa_vip && Number(q.deposit_paid_usd || 0) > 0
			? `<div class="small mt-1" style="color:#065f46;font-weight:700;">✅ Anticipo Preventa VIP ya registrado: $${Number(q.deposit_paid_usd || 0).toFixed(2)} USD · Saldo restante al arribo: $${Math.max(Number(q.grand_total || 0) - Number(q.deposit_paid_usd || 0), 0).toFixed(2)} USD (se anotará en la Nota de Entrega).</div>`
			: "";
		const d = new frappe.ui.Dialog({
			title: `Convertir ${q.name} a Nota de Entrega`,
			fields: [
				{
					fieldtype: "HTML",
					fieldname: "info",
					options: `
						<div class="alert alert-info" style="margin-bottom:10px;">
							<div><strong>Cliente:</strong> ${frappe.utils.escape_html(q.customer_name || q.customer)}</div>
							<div><strong>Total Cotizado:</strong> $${Number(q.grand_total || 0).toFixed(2)} (${Number(q.items_count || 0)} productos)</div>
							${vipDepositNotice}
							<div class="small mt-1">Al confirmar, se emitirá una Nota de Entrega oficial con estos mismos precios y <strong>ahora sí se descontará el inventario</strong>.</div>
						</div>
					`,
				},
				{
					label: "Fecha de Vencimiento",
					fieldname: "fecha_vencimiento",
					fieldtype: "Date",
					reqd: 1,
					default: defaultDue,
				},
				{
					label: "Correo electrónico del cliente",
					fieldname: "customer_email",
					fieldtype: "Data",
					reqd: 1,
					default: q.customer_email || "",
					description: "Obligatorio para emitir y enviar la Nota de Entrega.",
				},
				{
					label: "Teléfono WhatsApp del cliente",
					fieldname: "customer_phone",
					fieldtype: "Data",
					reqd: 1,
					default: q.customer_phone || "",
					description: "Obligatorio para enviar la Nota de Entrega y recordatorios de vencimiento (Ej: 04141234567).",
				},
			],
			primary_action_label: "Emitir Nota de Entrega",
			primary_action: (values) => {
				const email = (values.customer_email || "").trim();
				if (!email || !email.includes("@")) {
					frappe.msgprint("Ingresa un correo electrónico válido para el cliente.");
					return;
				}
				const phone = (values.customer_phone || "").trim();
				if (phone.replace(/\D+/g, "").length < 10) {
					frappe.msgprint("Ingresa un teléfono WhatsApp válido para el cliente (ej. 04141234567).");
					return;
				}
				d.hide();
				frappe.call({
					method: "cima_ve.api.quotations.convert_quotation_to_delivery_note",
					args: {
						quotation: q.name,
						fecha_vencimiento: values.fecha_vencimiento,
						customer_email: email,
						customer_phone: phone,
					},
					freeze: true,
					freeze_message: "Convirtiendo cotización a Nota de Entrega...",
					callback: (r) => {
						if (r.message && r.message.delivery_note_result) {
							this.state.lastQuotationResult = null;
							this.state.lastInvoiceResult = r.message.delivery_note_result;
							this.renderResultBanner();
							frappe.show_alert({
								message: `Nota de Entrega ${r.message.delivery_note} emitida desde ${q.name}`,
								indicator: "green",
							});
							this.loadQuotations();
							this.loadInventory(true);
						}
					},
				});
			},
		});
		d.show();
	}

	cancelQuotation(qName) {
		frappe.confirm(
			`¿Seguro que deseas anular la cotización <strong>${frappe.utils.escape_html(qName)}</strong>? (No afecta inventario)`,
			() => {
				frappe.call({
					method: "cima_ve.api.quotations.cancel_quick_quotation",
					args: { quotation: qName },
					freeze: true,
					freeze_message: "Anulando cotización...",
					callback: () => {
						frappe.show_alert({ message: `Cotización ${qName} anulada`, indicator: "orange" });
						this.loadQuotations();
					},
				});
			}
		);
	}

	renderResultBanner() {
		const box = this.wrapper.find("#cima-result-area");
		const qRes = this.state.lastQuotationResult;
		if (qRes && !this.state.lastInvoiceResult) {
			const qName = qRes.quotation || "";
			const qEsc = frappe.utils.escape_html(qName);
			const isVip = Boolean(qRes.is_preventa_vip);
			const pdfHref = qRes.pdf_url || `/api/method/cima_ve.api.quotations.download_quotation_pdf?quotation=${encodeURIComponent(qName)}`;
			const bsRate = this.getBsRate();
			const bannerBs = !isVip && bsRate > 0 ? ` (${this.formatBs(Number(qRes.grand_total || 0) * bsRate)})` : "";
			const discNote = Number(qRes.discount_amount || 0) > 0
				? ` · <strong>Descuento:</strong> -$${Number(qRes.discount_amount).toFixed(2)}`
				: (qRes.apply_auto_discount === false && !isVip ? ` · <strong>Sin descuento automático (&gt;$500)</strong>` : "");
			const vipSplitNote = isVip
				? ` · <strong>Anticipo 40%:</strong> $${Number(qRes.deposit_required_usd || 0).toFixed(2)} USD · <strong>Saldo 60% al arribo:</strong> $${Number(qRes.balance_on_arrival_usd || 0).toFixed(2)} USD`
				: "";
			const bannerStyle = isVip
				? "background:#fffbeb;border-color:#f59e0b;color:#78350f;"
				: "background:#eff6ff;border-color:#93c5fd;color:#1e3a8a;";
			const bannerHeading = isVip
				? "🌟 Reserva Preventa VIP guardada (Solo Divisas · Sin descontar inventario):"
				: "📋 Cotización guardada (Sin descontar inventario):";
			const pdfTitle = isVip ? `Reserva Preventa VIP — ${qEsc}` : `Cotización — ${qEsc}`;
			const pdfFile = isVip ? `Reserva_Preventa_VIP_${qEsc}.pdf` : `Cotizacion_${qEsc}.pdf`;
			box.html(`
				<div class="cima-result-banner" style="${bannerStyle}">
					<div><strong>${bannerHeading}</strong> ${qEsc} — Cliente: ${frappe.utils.escape_html(qRes.customer_name || qRes.customer || "")} — Total: ${frappe.utils.escape_html(qRes.currency || "USD")} ${Number(qRes.grand_total || 0).toFixed(2)}${bannerBs}</div>
					<div class="small mt-1">
						<strong>Válida hasta:</strong> ${frappe.utils.escape_html(qRes.valid_till || "")}${vipSplitNote}${discNote} ·
						<a href="${pdfHref}" data-cima-pdf-url="${pdfHref}" data-cima-title="${pdfTitle}" data-cima-filename="${pdfFile}" style="font-weight:700;">Ver / Compartir PDF</a> ·
						<a href="javascript:void(0)" data-action="tab-quotations" style="font-weight:700;">Ver en Cotizaciones</a>
					</div>
				</div>
			`);
			return;
		}
		const res = this.state.lastInvoiceResult;
		if (!res) {
			box.empty();
			return;
		}
		const seller = res.seller || {};
		const coSeller = res.co_seller || null;
		const primaryLabel = seller.fullname || seller.user || frappe.session.user_fullname || frappe.session.user || "";
		const sellerLabel = (res.is_shared_sale && coSeller)
			? `🤝 ${primaryLabel} (${Number(seller.share_pct || 50)}%) + ${coSeller.fullname || coSeller.user} (${Number(coSeller.share_pct || 50)}%)`
			: primaryLabel;
		const docName = res.delivery_note || res.invoice_name || "";
		const pdfHref = docName
			? `/api/method/cima_ve.api.delivery_notes.download_delivery_note_pdf?delivery_note=${encodeURIComponent(docName)}`
			: "";
		const pdfLink = docName
			? ` · <a href="${pdfHref}" data-cima-pdf-url="${pdfHref}" data-cima-title="Nota de Entrega — ${frappe.utils.escape_html(docName)}" data-cima-filename="Nota_de_Entrega_${frappe.utils.escape_html(docName)}.pdf" style="font-weight:700;">Descargar PDF</a>`
			: "";
		const notesLink = this.isAdmin()
			? ` · <a href="/app/notas-entrega" style="font-weight:700;">Gestionar en Notas de Entrega</a>`
			: ` · <a href="/app/notas-entrega" style="font-weight:700;">Ver en Mis Notas de Entrega</a>`;
		const discItems = res.discounted_items || [];
		const gi = res.discount_info || {};
		const globalDiscParts = [];
		if (Number(gi.auto_discount_amount || 0) > 0) {
			globalDiscParts.push(`Auto ${Number(gi.auto_discount_pct).toFixed(2)}% (-$${Number(gi.auto_discount_amount).toFixed(2)})`);
		}
		if (Number(gi.manual_discount_amount || 0) > 0) {
			globalDiscParts.push(`Manual ${Number(gi.manual_discount_pct).toFixed(2)}% (-$${Number(gi.manual_discount_amount).toFixed(2)})`);
		}
		const globalDiscLine = globalDiscParts.length
			? `<div class="small mt-1 cima-text-warn"><strong>Descuento global en Nota de Entrega:</strong> ${frappe.utils.escape_html(globalDiscParts.join(" + "))}</div>`
			: "";
		const discountLine = discItems.length
			? `<div class="small mt-1 cima-text-warn"><strong>Descuentos por producto:</strong> ${discItems
					.map((d) => `${frappe.utils.escape_html(d.item_name || d.item_code)} ($${Number(d.price_list_rate).toFixed(2)} → $${Number(d.rate).toFixed(2)})`)
					.join(", ")}</div>`
			: "";
		const commInfo = res.commission || {};
		const commOptText = commInfo.option ? ` · <strong>Modalidad:</strong> ${frappe.utils.escape_html(commInfo.option)}` : "";
		const svcParts = res.service_parts || {};
		const svcPartsBits = [];
		if (Number(svcParts.internal_parts_cost || 0) > 0 || svcParts.internal_parts_stock_entry) {
			const seTag = svcParts.internal_parts_stock_entry ? ` (${frappe.utils.escape_html(svcParts.internal_parts_stock_entry)})` : "";
			svcPartsBits.push(`Inventario: -$${Number(svcParts.internal_parts_cost || 0).toFixed(2)}${seTag}`);
		}
		if (Number(svcParts.external_part_cost || 0) > 0) {
			const extDet = svcParts.external_part_detail ? ` · ${frappe.utils.escape_html(svcParts.external_part_detail)}` : "";
			svcPartsBits.push(`Externo: -$${Number(svcParts.external_part_cost || 0).toFixed(2)}${extDet}`);
		}
		const svcPartsLine = (svcParts.has_parts || commInfo.commission_basis === "margin")
			? `<div class="small mt-1" style="color:#0f766e;"><strong>🔧 Servicio Técnico (solo interno — oculto en factura al cliente):</strong> ${svcPartsBits.length ? `${svcPartsBits.join(" | ")} · ` : ""}<strong>Margen neto:</strong> $${Number(commInfo.margin_amount || 0).toFixed(2)} · <strong>Comisión técnico:</strong> $${Number(commInfo.commission_amount || 0).toFixed(2)}</div>`
			: "";
		const dueDateText = res.fecha_vencimiento ? ` · <strong>Vence:</strong> ${frappe.utils.escape_html(res.fecha_vencimiento)}` : "";
		const bsRate = this.getBsRate();
		const bannerBs = bsRate > 0 ? ` (${this.formatBs(Number(res.grand_total || 0) * bsRate)})` : "";
		box.html(`
			<div class="cima-result-banner">
				<div><strong>Nota de Entrega emitida:</strong> ${frappe.utils.escape_html(docName)} — Total: ${frappe.utils.escape_html(res.currency)} ${Number(res.grand_total).toFixed(2)}${bannerBs}</div>
				<div class="small mt-1">
					<strong>Vendedor:</strong> ${frappe.utils.escape_html(sellerLabel)}${commOptText}${dueDateText} ·
					<strong>Estado:</strong> ${frappe.utils.escape_html(res.ve_ne_estado || "Pendiente")}${notesLink}${pdfLink}
				</div>
				${svcPartsLine}
				${globalDiscLine}
				${discountLine}
			</div>
		`);
	}
}
