frappe.pages["carga-productos"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({
		parent: wrapper,
		title: "Carga por Lote",
		single_column: true,
	});

	wrapper.cimaProductLoader = new CimaProductLoader(page, wrapper);
};

frappe.pages["carga-productos"].on_page_show = function (wrapper) {
	const draft = frappe.cimaAssistantProductDraft;
	if (!draft) return;
	delete frappe.cimaAssistantProductDraft;
	wrapper.cimaProductLoader.offerAssistantDraft(draft);
};

class CimaProductLoader {
	constructor(page, wrapper) {
		this.page = page;
		this.wrapper = $(wrapper);
		this.state = {
			activeTab: "nuevo",
			bootstrap: {
				warehouses: [],
				item_groups: [],
				uoms: [],
				default_warehouse: "",
				default_item_group: "Products",
				default_uom: "Nos",
				detal_price_list: "",
				mayor_price_list: "",
				exchange_rate: {},
			},
			newImage: { fileName: "", base64: "" },
			reviewingProduct: false,
			products: [],
			batchItems: [],
			canManageProducts: true,
			canManagePurchasing: false,
			purchase: {
				loaded: false,
				suppliers: [],
				warehouses: [],
				itemResults: [],
				orderItems: [],
				openItems: [],
				shipments: [],
				defaultWarehouse: "",
				companyCurrency: "",
				canCreateSupplier: false,
				canCreatePurchaseOrder: false,
				canReadShipments: false,
				canCreateShipment: false,
				canWriteShipments: false,
				canReceiveShipments: false,
				canCreateLandedCostVoucher: false,
				currencies: [],
				expenseAccounts: [],
				receiptRequestIds: {},
			},
		};

		this.renderShell();
		this.bindEvents();
		this.loadBootstrap();
	}

	offerAssistantDraft(draft) {
		const root = this.wrapper;
		this.switchTab("nuevo");
		const alert = root.find("#cp-alert-area");
		const fields = root.find("#cp-new-name, #cp-new-code, #cp-new-desc, #cp-new-cost, #cp-new-detal, #cp-new-mayor, #cp-new-image");
		const applyDraft = () => {
			root.find("#cp-new-name").val(draft.item_name);
			root.find("#cp-new-code").val(draft.item_code || "");
			root.find("#cp-new-desc").val(draft.description || "");
			root.find("#cp-new-cost, #cp-new-detal, #cp-new-mayor, #cp-new-image").val("");
			root.find("#cp-new-qty").val("0");
			root.find("#cp-new-web").prop("checked", false);
			root.find("#cp-new-detal-bs, #cp-new-mayor-bs").text("");
			root.find("#cp-new-img-preview").text("Sin imagen");
			this.state.newImage = { fileName: "", base64: "" };
			alert.html('<div class="alert alert-info">Borrador de Asistente CIMA. Revisa y completa los campos; aún no se ha creado ningún producto.</div>');
		};
		if (fields.toArray().some((field) => field.value) || Number(root.find("#cp-new-qty").val()) > 0) {
			alert.html('<div class="alert alert-info">Hay un formulario en curso. <button type="button" class="btn btn-default btn-sm">Reemplazar con el borrador de Asistente CIMA</button></div>');
			alert.find("button").one("click", applyDraft);
		} else {
			applyDraft();
		}
	}

	getBsRate() {
		const fx = this.state.bootstrap?.exchange_rate || {};
		return Number(fx.adjusted_rate || fx.bcv_rate || 0);
	}

	formatBs(usd) {
		const rate = this.getBsRate();
		if (rate <= 0 || !usd) return "";
		const bs = Number(usd || 0) * rate;
		return `≈ Bs. ${bs.toLocaleString("es-VE", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
	}

	renderShell() {
		const html = `
			<div class="cima-cp-shell">
				<div class="cima-cp-hero">
					<div class="cima-hero-brand">
						<img src="/assets/cima_ve/images/cima-logo-blanco.png" alt="CIMA" class="cima-hero-logo" onerror="this.style.display='none'" />
						<div>
							<h2>Carga por Lote</h2>
							<p>Crea productos, registra compras en camino y separa la entrada directa de inventario.</p>
						</div>
					</div>
					<div class="cima-cp-hero-actions">
						<button type="button" class="cima-cp-btn-nav" data-nav="venta-rapida">Facturación Rápida</button>
						<button type="button" class="cima-cp-btn-nav" data-nav="notas-entrega">Notas de Entrega</button>
					</div>
				</div>

				<div id="cp-alert-area"></div>

				<div class="cima-cp-tabs">
					<button type="button" class="cima-cp-tab active" data-tab="nuevo">+ Nuevo Producto</button>
					<button type="button" class="cima-cp-tab" data-tab="compras">Compras y Embarques</button>
					<button type="button" class="cima-cp-tab" data-tab="lote">Entrada directa de inventario</button>
					<button type="button" class="cima-cp-tab" data-tab="catalogo">Catálogo Rápido (Precios e Imágenes)</button>
				</div>

				<div id="cp-view-nuevo" class="cima-cp-card">
					<div class="cima-cp-card-title">
						<span>Registrar Nuevo Producto</span>
						<span class="small text-muted" id="cp-fx-badge"></span>
					</div>

					<div class="cima-cp-grid-2">
						<div class="form-group">
							<label class="control-label">Nombre del Producto *</label>
							<input type="text" id="cp-new-name" class="form-control" placeholder="Ej. Cargador USB-C 20W Original" />
						</div>
						<div class="form-group">
							<label class="control-label">Código / SKU (opcional — se autogenera si lo dejas vacío)</label>
							<input type="text" id="cp-new-code" class="form-control" placeholder="Ej. CARG-USBC-20W" />
						</div>
					</div>

					<div class="cima-cp-grid-3">
						<div class="form-group">
							<label class="control-label">Categoría</label>
							<select id="cp-new-group" class="form-control"></select>
						</div>
						<div class="form-group">
							<label class="control-label">Unidad de Medida</label>
							<select id="cp-new-uom" class="form-control"></select>
						</div>
						<div class="form-group">
							<label class="control-label">Almacén Inicial</label>
							<select id="cp-new-warehouse" class="form-control"></select>
						</div>
					</div>

					<div class="cima-cp-grid-3">
						<div class="form-group">
							<label class="control-label">Costo Unitario ($ USD)</label>
							<input type="number" step="0.01" min="0" id="cp-new-cost" class="form-control" placeholder="0.00" />
						</div>
						<div class="form-group">
							<label class="control-label">Precio Detal ($ USD)</label>
							<input type="number" step="0.01" min="0" id="cp-new-detal" class="form-control" placeholder="0.00" />
							<div class="small text-muted mt-1" id="cp-new-detal-bs"></div>
						</div>
						<div class="form-group">
							<label class="control-label">Precio Mayor ($ USD)</label>
							<input type="number" step="0.01" min="0" id="cp-new-mayor" class="form-control" placeholder="0.00" />
							<div class="small text-muted mt-1" id="cp-new-mayor-bs"></div>
						</div>
					</div>

					<div class="cima-cp-grid-2">
						<div class="form-group">
							<label class="control-label">Cantidad inicial (entrada directa)</label>
							<input type="number" step="1" min="0" id="cp-new-qty" class="form-control" value="0" />
							<div class="small text-muted mt-1">Solo úsala para mercancía que ya recibiste; una compra en camino no aumenta stock.</div>
						</div>
						<div class="form-group">
							<label class="control-label">Descripción breve (opcional)</label>
							<input type="text" id="cp-new-desc" class="form-control" placeholder="Detalles para vendedores y Tienda Web" />
						</div>
					</div>

					<div class="cima-cp-grid-2" style="align-items:center;">
						<div class="form-group">
							<label class="control-label">Imagen del Producto (para /tienda y catálogo)</label>
							<div style="display:flex;gap:12px;align-items:center;">
								<div class="cima-cp-img-preview" id="cp-new-img-preview">Sin imagen</div>
								<div>
									<input type="file" id="cp-new-image" class="form-control input-sm" accept="image/*" />
									<div class="small text-muted mt-1">PNG, JPG o WEBP (máx. 5 MB).</div>
								</div>
							</div>
						</div>
						<div class="form-group">
							<label style="display:flex;align-items:center;gap:8px;cursor:pointer;margin-top:14px;">
								<input type="checkbox" id="cp-new-web" checked />
								<span>Habilitar para venta y Tienda Web (/tienda)</span>
							</label>
						</div>
					</div>

					<div class="mt-3">
						<button type="button" class="btn btn-primary" id="cp-btn-create-product">
							Guardar Producto
						</button>
					</div>
				</div>

				<div id="cp-view-lote" style="display:none;">
					<div class="cima-cp-batch-layout">
						<div class="cima-cp-card">
							<div class="cima-cp-card-title">
								<span>1. Buscar Producto Existente</span>
							</div>
							<div class="form-group">
								<input type="text" id="cp-batch-search" class="form-control" placeholder="Buscar por nombre, SKU o categoría..." />
							</div>
							<div id="cp-batch-search-results" style="max-height:460px;overflow:auto;"></div>
						</div>

						<div class="cima-cp-card">
							<div class="cima-cp-card-title">
								<span>Entrada directa de inventario</span>
								<button type="button" class="btn btn-xs btn-default" id="cp-btn-clear-batch">Limpiar</button>
							</div>
							<div class="cima-cp-grid-2">
								<div class="form-group">
									<label class="control-label">Almacén Destino *</label>
									<select id="cp-batch-warehouse" class="form-control"></select>
								</div>
								<div class="form-group">
									<label class="control-label">Referencia / Proveedor del Lote</label>
									<input type="text" id="cp-batch-ref" class="form-control" placeholder="Ej. Lote Noviembre - Pantallas y Cargadores" />
								</div>
							</div>
							<div class="table-responsive">
								<table class="table table-bordered table-sm">
									<thead>
										<tr>
											<th>Producto</th>
											<th style="width:85px;">Cant.</th>
											<th style="width:95px;">Costo ($)</th>
											<th style="width:95px;">Detal ($)</th>
											<th style="width:95px;">Mayor ($)</th>
											<th style="width:36px;"></th>
										</tr>
									</thead>
									<tbody id="cp-batch-tbody"></tbody>
								</table>
							</div>
							<div class="d-flex justify-content-between align-items-center mt-2" style="display:flex;justify-content:space-between;align-items:center;">
								<div class="small text-muted" id="cp-batch-summary">0 productos en el lote</div>
								<button type="button" class="btn btn-success" id="cp-btn-submit-batch">
									Confirmar Entrada de Lote
								</button>
							</div>
						</div>
					</div>
				</div>

				<div id="cp-view-compras" style="display:none;">
					<div class="cima-cp-card" id="cp-order-form">
						<div class="cima-cp-card-title">
							<span>Compra en camino — Orden ERPNext</span>
							<div style="display:flex;gap:8px;">
								<button type="button" class="btn btn-xs btn-default" id="cp-btn-supplier-history">Historial del proveedor</button>
								<button type="button" class="btn btn-xs btn-primary" id="cp-btn-new-supplier">Nuevo proveedor</button>
							</div>
						</div>
						<div class="alert alert-info">Guardar la orden no aumenta el inventario disponible. El stock cambia únicamente al registrar una recepción en ERPNext.</div>
						<div class="cima-cp-grid-2">
							<div class="form-group">
								<label class="control-label">Proveedor *</label>
								<select id="cp-purchase-supplier" class="form-control"><option value="">Selecciona un proveedor</option></select>
							</div>
							<div class="form-group">
								<label class="control-label">Almacén esperado *</label>
								<select id="cp-purchase-warehouse" class="form-control"></select>
							</div>
						</div>
						<div class="cima-cp-grid-2">
							<div class="form-group">
								<label class="control-label">Fecha esperada en orden</label>
								<input type="date" id="cp-purchase-schedule-date" class="form-control" />
							</div>
							<div class="form-group">
								<label class="control-label">Buscar producto</label>
								<input type="text" id="cp-purchase-search" class="form-control" placeholder="Buscar por nombre o SKU..." />
							</div>
						</div>
						<div id="cp-purchase-search-results" class="mb-3"></div>
						<div class="table-responsive">
							<table class="table table-bordered table-sm">
								<thead><tr><th>Producto / SKU</th><th style="width:110px;">Cantidad</th><th style="width:140px;">Costo unitario</th><th>Almacén</th><th style="width:36px;"></th></tr></thead>
								<tbody id="cp-purchase-order-tbody"></tbody>
							</table>
						</div>
						<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;">
							<div class="small text-muted" id="cp-purchase-order-summary">0 productos</div>
							<button type="button" class="btn btn-success" id="cp-btn-submit-purchase">Crear orden de compra</button>
						</div>
					</div>

					<div class="cima-cp-card" id="cp-shipment-form">
						<div class="cima-cp-card-title"><span>Embarques independientes — Consolida órdenes o divide una orden</span></div>
						<p class="small text-muted">Indica cantidades y opcionalmente el volumen (CBM) de cada línea. Una misma orden puede repartirse entre varios embarques y un embarque puede reunir varias órdenes.</p>
						<div class="table-responsive">
							<table class="table table-bordered table-sm">
								<thead><tr><th>Orden / Proveedor</th><th>Producto</th><th>Disponible para embarcar</th><th style="width:110px;">Cantidad a asignar</th><th style="width:165px;">CBM línea <span class="text-muted">(opcional)</span></th><th>Almacén</th></tr></thead>
								<tbody id="cp-open-po-tbody"></tbody>
							</table>
						</div>
						<div class="cima-cp-grid-3">
							<div class="form-group"><label class="control-label">Empresa naviera / Transportista</label><input id="cp-shipment-carrier" class="form-control" placeholder="Ej. Maersk, MSC, Cargo King, DHL..." /></div>
							<div class="form-group"><label class="control-label">Número de tracking</label><input id="cp-shipment-tracking" class="form-control" /></div>
							<div class="form-group"><label class="control-label">Llegada estimada (ETA)</label><input id="cp-shipment-eta" type="date" class="form-control" /></div>
						</div>
						<div class="cima-cp-grid-3">
							<div class="form-group">
								<label class="control-label">CBM total del flete</label>
								<input id="cp-shipment-total-cbm" type="number" min="0" step="0.0001" class="form-control" value="0" />
								<div class="small text-muted mt-1" id="cp-shipment-cbm-rate">Se suma de las líneas o escribe el CBM facturado por la naviera.</div>
							</div>
							<div class="form-group"><label class="control-label">Motivo si la naviera no proporciona tracking</label><input id="cp-shipment-tracking-reason" class="form-control" placeholder="No se proporciona tracking para este envío" /></div>
							<div class="form-group"><label class="control-label">Estado inicial</label><select id="cp-shipment-status" class="form-control"><option>Borrador</option><option>En tránsito</option><option>Llegado a puerto</option><option>En aduana</option><option>En destino</option><option>Incidente</option></select></div>
						</div>
						<div class="cima-cp-grid-2">
							<div class="form-group"><label class="control-label">Reparto del flete</label><select id="cp-shipment-allocation-basis" class="form-control"><option value="volume">Por Volumen (CBM — productos de distinto tamaño)</option><option value="value">Por Valor de compra (FOB)</option><option value="quantity">Por Cantidad (productos de tamaño similar)</option></select></div>
							<div class="form-group"><label class="control-label">Tipo de cargo principal</label><select id="cp-shipment-charge-type" class="form-control"><option>Flete</option><option>Aduana</option><option>Seguro</option><option>Otro</option><option>Comisión interbancaria</option></select></div>
						</div>
						<div class="cima-cp-grid-3">
							<div class="form-group"><label class="control-label">Descripción del flete / cargo</label><input id="cp-shipment-charge-description" class="form-control" placeholder="Flete marítimo / aéreo del embarque" /></div>
							<div class="form-group"><label class="control-label">Monto y moneda del flete</label><div style="display:flex;gap:6px;"><input id="cp-shipment-charge-amount" type="number" min="0" step="0.01" class="form-control" value="0" /><select id="cp-shipment-charge-currency" class="form-control" style="max-width:100px;"></select></div></div>
							<div class="form-group"><label class="control-label">Tasa histórica a moneda compañía</label><input id="cp-shipment-charge-rate" type="number" min="0.000000001" step="0.000001" class="form-control" value="1" /></div>
						</div>
						<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:8px;padding:12px 14px;margin-bottom:12px;">
							<div class="small" style="font-weight:600;margin-bottom:8px;">Comisión interbancaria global (opcional — prorrateada por valor de compra)</div>
							<div class="cima-cp-grid-3">
								<div class="form-group" style="margin-bottom:4px;"><label class="control-label">Monto y moneda de la comisión</label><div style="display:flex;gap:6px;"><input id="cp-shipment-bank-fee-amount" type="number" min="0" step="0.01" class="form-control" value="0" /><select id="cp-shipment-bank-fee-currency" class="form-control" style="max-width:100px;"></select></div></div>
								<div class="form-group" style="margin-bottom:4px;"><label class="control-label">Tasa histórica comisión</label><input id="cp-shipment-bank-fee-rate" type="number" min="0.000000001" step="0.000001" class="form-control" value="1" /></div>
								<div class="form-group" style="margin-bottom:4px;"><label class="control-label">Referencia / banco</label><input id="cp-shipment-bank-fee-description" class="form-control" placeholder="Ej. Transferencia SWIFT / Wire" /></div>
							</div>
							<div class="small text-muted">La comisión bancaria se reparte proporcionalmente al valor FOB de cada línea; el flete usa la base elegida arriba (CBM, Valor o Cantidad).</div>
						</div>
						<div class="form-group"><label class="control-label">Cuenta de gasto aprobada para valorar (opcional)</label><select id="cp-shipment-expense-account" class="form-control"><option value="">Selecciona solo si usarás un borrador de costo</option></select></div>
						<p class="small text-muted">Si eliges reparto por Volumen (CBM) y alguna línea no tiene CBM ni volumen en ficha, el cálculo propone valor de compra automáticamente. La tasa se conserva como dato histórico.</p>
						<div class="form-group"><label class="control-label">Notas internas</label><textarea id="cp-shipment-notes" class="form-control" rows="2"></textarea></div>
						<div style="display:flex;justify-content:space-between;align-items:center;gap:10px;">
							<div id="cp-shipment-summary" class="small text-muted">No hay líneas seleccionadas.</div>
							<button type="button" class="btn btn-primary" id="cp-btn-create-shipment">Crear embarque</button>
						</div>
					</div>

					<div class="cima-cp-card" id="cp-shipment-list">
						<div class="cima-cp-card-title"><span>Seguimiento manual de embarques</span><div style="display:flex;gap:8px;"><button type="button" class="btn btn-xs btn-default" id="cp-btn-download-transit-pdf">Descargar Productos en camino</button><button type="button" class="btn btn-xs btn-default" id="cp-btn-refresh-shipments">Actualizar</button></div></div>
						<div class="table-responsive">
							<table class="table table-bordered table-hover table-sm">
								<thead><tr><th>Embarque</th><th>Transporte</th><th>Recepción en almacén</th><th>Naviera / tracking / CBM</th><th>ETA</th><th>Órdenes, productos y costo puesto estimado</th><th>Acciones</th></tr></thead>
								<tbody id="cp-shipments-tbody"></tbody>
							</table>
						</div>
					</div>
				</div>

				<div id="cp-view-catalogo" class="cima-cp-card" style="display:none;">
					<div class="cima-cp-card-title">
						<span>Catálogo Rápido — Editar Precios e Imágenes</span>
						<div style="display:flex;gap:8px;align-items:center;">
							<input type="text" id="cp-cat-search" class="form-control input-sm" style="width:260px;" placeholder="Buscar producto..." />
							<button type="button" class="btn btn-sm btn-default" id="cp-cat-refresh">Actualizar</button>
						</div>
					</div>
					<div class="table-responsive">
						<table class="table table-bordered table-hover table-sm">
							<thead>
								<tr>
									<th style="width:54px;">Foto</th>
									<th>Producto / SKU</th>
									<th>Categoría</th>
									<th class="text-right">Stock</th>
									<th class="text-right">Costo ($)</th>
									<th class="text-right">Detal ($)</th>
									<th class="text-right">Mayor ($)</th>
									<th style="width:100px;">Acción</th>
								</tr>
							</thead>
							<tbody id="cp-cat-tbody"></tbody>
						</table>
					</div>
				</div>
			</div>
		`;
		this.wrapper.find(".layout-main-section").html(html);
	}

	bindEvents() {
		const root = this.wrapper;

		root.on("click", "[data-nav]", (e) => {
			frappe.set_route($(e.currentTarget).attr("data-nav"));
		});

		root.on("click", ".cima-cp-tab", (e) => {
			const tab = $(e.currentTarget).attr("data-tab");
			this.switchTab(tab);
		});

		root.on("input", "#cp-new-detal", (e) => {
			const val = parseFloat($(e.target).val() || 0);
			root.find("#cp-new-detal-bs").text(this.formatBs(val));
		});

		root.on("input", "#cp-new-mayor", (e) => {
			const val = parseFloat($(e.target).val() || 0);
			root.find("#cp-new-mayor-bs").text(this.formatBs(val));
		});

		root.on("change", "#cp-new-image", async (e) => {
			const file = e.target.files && e.target.files[0];
			if (!file) {
				this.state.newImage = { fileName: "", base64: "" };
				root.find("#cp-new-img-preview").html("Sin imagen");
				return;
			}
			const b64 = await this.readFileAsDataUrl(file);
			this.state.newImage = { fileName: file.name, base64: b64 };
			root.find("#cp-new-img-preview").html(`<img src="${b64}" alt="Vista previa" />`);
		});

		root.on("click", "#cp-btn-create-product", () => this.submitNewProduct());

		let batchTimer = null;
		root.on("input", "#cp-batch-search", (e) => {
			clearTimeout(batchTimer);
			const q = $(e.target).val();
			batchTimer = setTimeout(() => this.loadProducts(q), 220);
		});

		root.on("change", "#cp-batch-warehouse", () => {
			this.loadProducts(root.find("#cp-batch-search").val() || "");
		});

		root.on("click", "[data-add-batch]", (e) => {
			const code = $(e.currentTarget).attr("data-add-batch");
			const prod = this.state.products.find((p) => p.item_code === code);
			if (prod) this.addProductToBatch(prod);
		});

		root.on("input change", "[data-batch-field]", (e) => {
			const idx = parseInt($(e.currentTarget).attr("data-batch-idx"), 10);
			const field = $(e.currentTarget).attr("data-batch-field");
			if (!this.state.batchItems[idx]) return;
			const raw = $(e.currentTarget).val();
			this.state.batchItems[idx][field] = raw === "" ? "" : parseFloat(raw);
			this.updateBatchSummary();
		});

		root.on("click", "[data-remove-batch]", (e) => {
			const idx = parseInt($(e.currentTarget).attr("data-remove-batch"), 10);
			this.state.batchItems.splice(idx, 1);
			this.renderBatchTable();
		});

		root.on("click", "#cp-btn-clear-batch", () => {
			this.state.batchItems = [];
			this.renderBatchTable();
		});

		root.on("click", "#cp-btn-submit-batch", () => this.submitBatch());

		let purchaseSearchTimer = null;
		root.on("input", "#cp-purchase-search", (e) => {
			clearTimeout(purchaseSearchTimer);
			const query = $(e.target).val();
			purchaseSearchTimer = setTimeout(() => this.searchPurchaseItems(query), 220);
		});

		root.on("click", "[data-add-purchase]", (e) => {
			const code = $(e.currentTarget).attr("data-add-purchase");
			const item = this.state.purchase.itemResults.find((row) => row.item_code === code);
			if (item) this.addPurchaseItem(item);
		});

		root.on("input change", "[data-purchase-field]", (e) => {
			const idx = parseInt($(e.currentTarget).attr("data-purchase-idx"), 10);
			const field = $(e.currentTarget).attr("data-purchase-field");
			if (!this.state.purchase.orderItems[idx]) return;
			this.state.purchase.orderItems[idx][field] = $(e.currentTarget).val();
			this.updatePurchaseOrderSummary();
		});

		root.on("click", "[data-remove-purchase]", (e) => {
			const idx = parseInt($(e.currentTarget).attr("data-remove-purchase"), 10);
			this.state.purchase.orderItems.splice(idx, 1);
			this.renderPurchaseOrderItems();
		});

		root.on("input change", "[data-shipment-qty], [data-shipment-cbm]", () => this.updateShipmentSummary());
		root.on("input change", "#cp-shipment-total-cbm", (e) => {
			const val = Number($(e.currentTarget).val() || 0);
			e.currentTarget.dataset.manual = val > 0 ? "1" : "";
			this.updateShipmentSummary();
		});
		root.on("input change", "#cp-shipment-charge-amount, #cp-shipment-charge-rate", () => this.updateShipmentSummary());
		root.on("click", "[data-calc-cbm]", (e) => {
			const idx = $(e.currentTarget).attr("data-calc-cbm");
			const targetInput = root.find(`[data-shipment-cbm="${idx}"]`);
			this.openCbmCalculatorDialog((cbm) => {
				targetInput.val(cbm).trigger("input");
			});
		});
		root.on("click", "#cp-btn-submit-purchase", () => this.submitPurchaseOrder());
		root.on("click", "#cp-btn-create-shipment", () => this.submitShipment());
		root.on("click", "#cp-btn-new-supplier", () => this.openSupplierDialog());
		root.on("click", "#cp-btn-supplier-history", () => this.showSupplierHistory());
		root.on("click", "#cp-btn-refresh-shipments", () => this.refreshShipments());
		root.on("click", "#cp-btn-download-transit-pdf", () => {
			window.open("/api/method/cima_ve.api.purchasing.download_products_in_transit_pdf", "_blank", "noopener");
		});
		root.on("click", "[data-edit-shipment]", (e) => {
			const name = $(e.currentTarget).attr("data-edit-shipment");
			const shipment = this.state.purchase.shipments.find((row) => row.name === name);
			if (shipment) this.openShipmentDialog(shipment);
		});
		root.on("click", "[data-cost-shipment]", (e) => {
			const name = $(e.currentTarget).attr("data-cost-shipment");
			const shipment = this.state.purchase.shipments.find((row) => row.name === name);
			if (shipment) this.openShipmentCostDialog(shipment);
		});
		root.on("click", "[data-receive-shipment]", (e) => {
			const name = $(e.currentTarget).attr("data-receive-shipment");
			const shipment = this.state.purchase.shipments.find((row) => row.name === name);
			if (shipment) this.openShipmentReceiptDialog(shipment);
		});
		root.on("click", "[data-create-lcv]", (e) => {
			const name = $(e.currentTarget).attr("data-create-lcv");
			const shipment = this.state.purchase.shipments.find((row) => row.name === name);
			if (shipment) this.createLandedCostVoucherDraft(shipment);
		});
		root.on("click", "[data-open-lcv]", (e) => {
			frappe.set_route("Form", "Landed Cost Voucher", $(e.currentTarget).attr("data-open-lcv"));
		});
		root.on("change", "#cp-shipment-charge-currency", () => {
			const currency = root.find("#cp-shipment-charge-currency").val();
			root.find("#cp-shipment-charge-rate").val(currency === this.state.purchase.companyCurrency ? "1" : "");
			this.updateShipmentSummary();
		});
		root.on("change", "#cp-shipment-bank-fee-currency", () => {
			const currency = root.find("#cp-shipment-bank-fee-currency").val();
			root.find("#cp-shipment-bank-fee-rate").val(currency === this.state.purchase.companyCurrency ? "1" : "");
		});

		let catTimer = null;
		root.on("input", "#cp-cat-search", (e) => {
			clearTimeout(catTimer);
			const q = $(e.target).val();
			catTimer = setTimeout(() => this.loadProducts(q), 220);
		});

		root.on("click", "#cp-cat-refresh", () => {
			this.loadProducts(root.find("#cp-cat-search").val() || "");
		});

		root.on("click", "[data-edit-product]", (e) => {
			const code = $(e.currentTarget).attr("data-edit-product");
			const prod = this.state.products.find((p) => p.item_code === code);
			if (prod) this.openQuickEditDialog(prod);
		});
	}

	switchTab(tab) {
		this.state.activeTab = tab;
		this.wrapper.find(".cima-cp-tab").removeClass("active");
		this.wrapper.find(`.cima-cp-tab[data-tab="${tab}"]`).addClass("active");
		this.wrapper.find("#cp-view-nuevo").toggle(tab === "nuevo");
		this.wrapper.find("#cp-view-lote").toggle(tab === "lote");
		this.wrapper.find("#cp-view-compras").toggle(tab === "compras");
		this.wrapper.find("#cp-view-catalogo").toggle(tab === "catalogo");
		if (tab === "lote" || tab === "catalogo") {
			const q = tab === "lote"
				? this.wrapper.find("#cp-batch-search").val()
				: this.wrapper.find("#cp-cat-search").val();
			this.loadProducts(q || "");
		}
		if (tab === "compras" && this.state.canManagePurchasing) this.loadPurchasingBootstrap();
	}

	readFileAsDataUrl(file) {
		return new Promise((resolve, reject) => {
			const reader = new FileReader();
			reader.onload = () => resolve(String(reader.result || ""));
			reader.onerror = () => reject(new Error("read_error"));
			reader.readAsDataURL(file);
		});
	}

	loadBootstrap() {
		frappe.call({
			method: "cima_ve.api.products.get_product_loader_bootstrap",
			callback: (r) => {
				if (!r.message) return;
				this.state.bootstrap = r.message;
				const b = r.message;
				this.state.canManageProducts = b.can_manage_products !== false;
				this.state.canManagePurchasing = Boolean(b.can_manage_purchasing);
				this.wrapper.find('[data-tab="nuevo"], [data-tab="lote"], [data-tab="catalogo"]').toggle(this.state.canManageProducts);
				this.wrapper.find('[data-tab="compras"]').toggle(this.state.canManagePurchasing);
				if (!this.state.canManageProducts && this.state.canManagePurchasing) {
					this.switchTab("compras");
				}

				const whHtml = (b.warehouses || [])
					.map((w) => `<option value="${frappe.utils.escape_html(w.name)}">${frappe.utils.escape_html(w.warehouse_name || w.name)}</option>`)
					.join("");
				const grpHtml = (b.item_groups || [])
					.map((g) => `<option value="${frappe.utils.escape_html(g)}">${frappe.utils.escape_html(g)}</option>`)
					.join("");
				const uomHtml = (b.uoms || [])
					.map((u) => `<option value="${frappe.utils.escape_html(u)}">${frappe.utils.escape_html(u)}</option>`)
					.join("");

				this.wrapper.find("#cp-new-warehouse, #cp-batch-warehouse").html(whHtml).val(b.default_warehouse || "");
				this.wrapper.find("#cp-new-group").html(grpHtml).val(b.default_item_group || "");
				this.wrapper.find("#cp-new-uom").html(uomHtml).val(b.default_uom || "");

				const fxRate = this.getBsRate();
				if (fxRate > 0) {
					this.wrapper.find("#cp-fx-badge").text(`Tasa referencia: Bs. ${fxRate.toFixed(2)} / USD`);
				}
				this.renderBatchTable();
			},
		});
	}

	loadPurchasingBootstrap(selectedSupplier = "") {
		if (this.state.purchase.loaded) return;
		frappe.call({
			method: "cima_ve.api.purchasing.get_purchasing_bootstrap",
			callback: (r) => {
				if (!r.message) return;
				const data = r.message;
				const purchase = this.state.purchase;
				purchase.loaded = true;
				purchase.suppliers = data.suppliers || [];
				purchase.warehouses = data.warehouses || [];
				purchase.defaultWarehouse = data.default_warehouse || "";
				purchase.companyCurrency = data.company_currency || "";
				purchase.currencies = data.currencies || [];
				purchase.expenseAccounts = data.expense_accounts || [];
				purchase.canCreateSupplier = Boolean(data.can_create_supplier);
				purchase.canCreatePurchaseOrder = Boolean(data.can_create_purchase_order);
				purchase.canReadShipments = Boolean(data.can_read_shipments);
				purchase.canCreateShipment = Boolean(data.can_create_shipment);
				purchase.canWriteShipments = Boolean(data.can_write_shipments);
				purchase.canReceiveShipments = Boolean(data.can_receive_shipments);
				purchase.canCreateLandedCostVoucher = Boolean(data.can_create_landed_cost_voucher);

				const suppliersHtml = purchase.suppliers
					.map((supplier) => `<option value="${frappe.utils.escape_html(supplier.name)}">${frappe.utils.escape_html(supplier.supplier_name || supplier.name)}${supplier.default_currency ? ` · ${frappe.utils.escape_html(supplier.default_currency)}` : ""}</option>`)
					.join("");
				const warehousesHtml = purchase.warehouses
					.map((warehouse) => `<option value="${frappe.utils.escape_html(warehouse.name)}">${frappe.utils.escape_html(warehouse.warehouse_name || warehouse.name)}</option>`)
					.join("");
				this.wrapper.find("#cp-purchase-supplier").html(`<option value="">Selecciona un proveedor</option>${suppliersHtml}`);
				if (selectedSupplier) this.wrapper.find("#cp-purchase-supplier").val(selectedSupplier);
				this.wrapper.find("#cp-purchase-warehouse").html(warehousesHtml).val(purchase.defaultWarehouse);
				const currenciesHtml = purchase.currencies.map((currency) => `<option value="${frappe.utils.escape_html(currency)}">${frappe.utils.escape_html(currency)}</option>`).join("");
				const accountsHtml = purchase.expenseAccounts.map((account) => `<option value="${frappe.utils.escape_html(account.name)}">${frappe.utils.escape_html(account.account_name || account.name)}</option>`).join("");
				this.wrapper.find("#cp-shipment-charge-currency").html(currenciesHtml).val(purchase.companyCurrency || "USD");
				this.wrapper.find("#cp-shipment-bank-fee-currency").html(currenciesHtml).val(purchase.companyCurrency || "USD");
				this.wrapper.find("#cp-shipment-expense-account").html(`<option value="">Sin imputación contable todavía</option>${accountsHtml}`);
				this.wrapper.find("#cp-shipment-charge-rate").val(this.wrapper.find("#cp-shipment-charge-currency").val() === purchase.companyCurrency ? "1" : "");
				this.wrapper.find("#cp-shipment-bank-fee-rate").val(this.wrapper.find("#cp-shipment-bank-fee-currency").val() === purchase.companyCurrency ? "1" : "");
				this.wrapper.find("#cp-btn-new-supplier").toggle(purchase.canCreateSupplier);
				this.wrapper.find("#cp-order-form").toggle(purchase.canCreatePurchaseOrder);
				this.wrapper.find("#cp-shipment-form").toggle(purchase.canCreateShipment && purchase.canReadShipments);
				this.wrapper.find("#cp-shipment-list").toggle(purchase.canReadShipments);
				this.renderPurchaseOrderItems();
				this.refreshOpenPurchaseOrderItems();
				this.refreshShipments();
			},
		});
	}

	searchPurchaseItems(query) {
		frappe.call({
			method: "cima_ve.api.purchasing.search_purchase_items",
			args: { query: query || "", limit: 50 },
			callback: (r) => {
				this.state.purchase.itemResults = r.message || [];
				this.renderPurchaseSearchResults();
			},
		});
	}

	renderPurchaseSearchResults() {
		const results = this.state.purchase.itemResults || [];
		const html = results.length
			? results.slice(0, 20).map((item) => {
				return `<div class="cima-cp-search-row">
					<div><strong>${frappe.utils.escape_html(item.item_name)}</strong><div class="small text-muted">${frappe.utils.escape_html(item.item_code)} · Introduce el costo en ${frappe.utils.escape_html(this.selectedSupplierCurrency())}</div></div>
					<button type="button" class="btn btn-xs btn-primary" data-add-purchase="${frappe.utils.escape_html(item.item_code)}">+ Agregar</button>
				</div>`;
			}).join("")
			: `<div class="small text-muted">Escribe para buscar artículos de inventario.</div>`;
		this.wrapper.find("#cp-purchase-search-results").html(html);
	}

	selectedSupplierCurrency() {
		const supplierName = this.wrapper.find("#cp-purchase-supplier").val();
		const supplier = this.state.purchase.suppliers.find((row) => row.name === supplierName);
		return supplier?.default_currency || this.state.purchase.companyCurrency || "USD";
	}

	addPurchaseItem(item) {
		if (!this.wrapper.find("#cp-purchase-supplier").val()) {
			return frappe.msgprint("Selecciona primero el proveedor para confirmar la moneda de la compra.");
		}
		const existing = this.state.purchase.orderItems.find((row) => row.item_code === item.item_code);
		if (existing) {
			existing.qty = Number(existing.qty || 0) + 1;
		} else {
			this.state.purchase.orderItems.push({
				item_code: item.item_code,
				item_name: item.item_name,
				qty: 1,
				rate: 0,
				warehouse: this.wrapper.find("#cp-purchase-warehouse").val() || this.state.purchase.defaultWarehouse,
			});
		}
		this.renderPurchaseOrderItems();
	}

	renderPurchaseOrderItems() {
		const rows = this.state.purchase.orderItems;
		const tbody = this.wrapper.find("#cp-purchase-order-tbody");
		if (!rows.length) {
			tbody.html('<tr><td colspan="5" class="text-center text-muted p-3">Busca y agrega los artículos de esta compra.</td></tr>');
			this.wrapper.find("#cp-purchase-supplier").prop("disabled", false);
			this.updatePurchaseOrderSummary();
			return;
		}
		this.wrapper.find("#cp-purchase-supplier").prop("disabled", true);
		const warehouses = this.state.purchase.warehouses
			.map((warehouse) => `<option value="${frappe.utils.escape_html(warehouse.name)}">${frappe.utils.escape_html(warehouse.warehouse_name || warehouse.name)}</option>`)
			.join("");
		tbody.html(rows.map((row, idx) => `
			<tr>
				<td><strong>${frappe.utils.escape_html(row.item_name)}</strong><div class="small text-muted">${frappe.utils.escape_html(row.item_code)}</div></td>
				<td><input type="number" min="0.0001" step="0.0001" class="form-control input-sm" data-purchase-idx="${idx}" data-purchase-field="qty" value="${row.qty}" /></td>
				<td><input type="number" min="0" step="0.0001" class="form-control input-sm" data-purchase-idx="${idx}" data-purchase-field="rate" value="${row.rate}" /></td>
				<td><select class="form-control input-sm" data-purchase-idx="${idx}" data-purchase-field="warehouse">${warehouses}</select></td>
				<td><button type="button" class="btn btn-xs btn-danger" data-remove-purchase="${idx}">✕</button></td>
			</tr>`).join(""));
		rows.forEach((row, idx) => tbody.find(`[data-purchase-idx="${idx}"][data-purchase-field="warehouse"]`).val(row.warehouse));
		this.updatePurchaseOrderSummary();
	}

	updatePurchaseOrderSummary() {
		const rows = this.state.purchase.orderItems;
		const count = rows.length;
		const qty = rows.reduce((total, row) => total + Number(row.qty || 0), 0);
		const total = rows.reduce((sum, row) => sum + Number(row.qty || 0) * Number(row.rate || 0), 0);
		this.wrapper.find("#cp-purchase-order-summary").text(
			`${count} producto(s) · ${qty} unidades · Total estimado: ${total.toFixed(2)} ${this.selectedSupplierCurrency()}`
		);
	}

	submitPurchaseOrder() {
		const supplier = this.wrapper.find("#cp-purchase-supplier").val();
		const items = this.state.purchase.orderItems;
		if (!supplier) return frappe.msgprint("Selecciona un proveedor para la orden.");
		if (!items.length) return frappe.msgprint("Agrega al menos un producto a la compra.");
		const payload = {
			supplier,
			items: JSON.stringify(items),
			warehouse: this.wrapper.find("#cp-purchase-warehouse").val() || "",
			schedule_date: this.wrapper.find("#cp-purchase-schedule-date").val() || "",
		};
		frappe.confirm("Se creará y enviará una orden de compra ERPNext. Esto no aumenta el stock disponible.", () => {
			frappe.call({
				method: "cima_ve.api.purchasing.create_purchase_order",
				args: payload,
				freeze: true,
				freeze_message: "Registrando compra en ERPNext...",
				callback: (r) => {
					if (!r.message?.ok) return;
					this.wrapper.find("#cp-alert-area").html(`<div class="alert alert-success">Orden <strong>${frappe.utils.escape_html(r.message.purchase_order)}</strong> creada para ${frappe.utils.escape_html(this.wrapper.find("#cp-purchase-supplier option:selected").text())}. El inventario no cambió.</div>`);
					this.state.purchase.orderItems = [];
					this.renderPurchaseOrderItems();
					this.refreshOpenPurchaseOrderItems();
				},
			});
		});
	}

	refreshOpenPurchaseOrderItems() {
		if (!this.state.canManagePurchasing || !this.state.purchase.canReadShipments) return;
		frappe.call({
			method: "cima_ve.api.purchasing.get_open_purchase_order_items",
			args: { limit: 1000 },
			callback: (r) => {
				this.state.purchase.openItems = r.message || [];
				this.renderOpenPurchaseOrderItems();
			},
		});
	}

	renderOpenPurchaseOrderItems() {
		const rows = this.state.purchase.openItems || [];
		const tbody = this.wrapper.find("#cp-open-po-tbody");
		if (!rows.length) {
			tbody.html('<tr><td colspan="6" class="text-center text-muted p-3">No hay líneas de compra pendientes para asignar.</td></tr>');
			this.updateShipmentSummary();
			return;
		}
		tbody.html(rows.map((row, idx) => `
			<tr>
				<td><strong>${frappe.utils.escape_html(row.purchase_order)}</strong><div class="small text-muted">${frappe.utils.escape_html(row.supplier)} · ${frappe.utils.escape_html(row.currency || "")}</div></td>
				<td><strong>${frappe.utils.escape_html(row.item_name || row.item_code)}</strong><div class="small text-muted">${frappe.utils.escape_html(row.item_code)}</div></td>
				<td>${Number(row.qty_available || 0).toLocaleString("es-VE")}</td>
				<td><input type="number" min="0" max="${Number(row.qty_available || 0)}" step="0.0001" class="form-control input-sm" data-shipment-qty="${idx}" value="0" /></td>
				<td>
					<div style="display:flex;gap:4px;align-items:center;">
						<input type="number" min="0" step="0.0001" class="form-control input-sm" data-shipment-cbm="${idx}" value="0" placeholder="0.0000" />
						<button type="button" class="btn btn-xs btn-default" title="Calcular CBM desde medidas en cm (L × A × H)" data-calc-cbm="${idx}">cm</button>
					</div>
				</td>
				<td>${frappe.utils.escape_html(row.warehouse || "")}</td>
			</tr>`).join(""));
		this.updateShipmentSummary();
	}

	openCbmCalculatorDialog(onApply) {
		const dialog = new frappe.ui.Dialog({
			title: "Calcular CBM desde medidas en cm",
			fields: [
				{ label: "Largo (cm)", fieldname: "length", fieldtype: "Float", reqd: 1 },
				{ label: "Ancho (cm)", fieldname: "width", fieldtype: "Float", reqd: 1 },
				{ label: "Alto (cm)", fieldname: "height", fieldtype: "Float", reqd: 1 },
				{ label: "Cantidad de cajas / bultos", fieldname: "boxes", fieldtype: "Int", default: 1, reqd: 1 },
			],
			primary_action_label: "Aplicar CBM",
			primary_action: (values) => {
				const l = Number(values.length || 0);
				const w = Number(values.width || 0);
				const h = Number(values.height || 0);
				const boxes = Number(values.boxes || 0);
				if (l <= 0 || w <= 0 || h <= 0 || boxes <= 0) {
					return frappe.msgprint("Ingresa medidas y cantidad de cajas mayores a 0.");
				}
				const cbm = Number(((l * w * h * boxes) / 1000000).toFixed(6));
				dialog.hide();
				if (typeof onApply === "function") onApply(cbm);
			},
		});
		dialog.show();
	}

	updateShipmentSummary() {
		let selected = 0;
		let sumLineCbm = 0;
		this.wrapper.find("[data-shipment-qty]").each((_, input) => {
			const qty = Number(input.value || 0);
			if (qty <= 0) return;
			selected += 1;
			const idx = input.dataset.shipmentQty;
			const cbmVal = Number(this.wrapper.find(`[data-shipment-cbm="${idx}"]`).val() || 0);
			if (cbmVal > 0) sumLineCbm += cbmVal;
		});
		const totalCbmEl = this.wrapper.find("#cp-shipment-total-cbm")[0];
		if (totalCbmEl && !totalCbmEl.dataset.manual) {
			totalCbmEl.value = sumLineCbm > 0 ? Number(sumLineCbm.toFixed(6)) : 0;
		}
		const totalCbm = Number(this.wrapper.find("#cp-shipment-total-cbm").val() || 0);
		const effectiveCbm = totalCbm > 0 ? totalCbm : sumLineCbm;
		const freightAmount = Number(this.wrapper.find("#cp-shipment-charge-amount").val() || 0);
		const freightRate = Number(this.wrapper.find("#cp-shipment-charge-rate").val() || 0);
		const freightBase = freightAmount > 0 && freightRate > 0 ? freightAmount * freightRate : 0;
		const currency = this.state.purchase.companyCurrency || "USD";
		if (effectiveCbm > 0 && freightBase > 0) {
			this.wrapper.find("#cp-shipment-cbm-rate").text(`Tarifa estimada: ${(freightBase / effectiveCbm).toFixed(2)} ${currency}/CBM (${effectiveCbm.toFixed(4)} CBM total)`);
		} else if (effectiveCbm > 0) {
			this.wrapper.find("#cp-shipment-cbm-rate").text(`Volumen registrado: ${effectiveCbm.toFixed(4)} CBM.`);
		} else {
			this.wrapper.find("#cp-shipment-cbm-rate").text("Se suma de las líneas o escribe el CBM facturado por la naviera.");
		}
		const cbmSuffix = effectiveCbm > 0 ? ` · ${effectiveCbm.toFixed(4)} CBM` : "";
		this.wrapper.find("#cp-shipment-summary").text(selected ? `${selected} línea(s) seleccionada(s) para el embarque${cbmSuffix}.` : "No hay líneas seleccionadas.");
	}

	submitShipment() {
		const lines = [];
		this.wrapper.find("[data-shipment-qty]").each((_, input) => {
			const qty = Number(input.value || 0);
			if (qty <= 0) return;
			const idx = Number(input.dataset.shipmentQty);
			const row = this.state.purchase.openItems[idx];
			const lineCbm = Number(this.wrapper.find(`[data-shipment-cbm="${idx}"]`).val() || 0);
			if (row) lines.push({
				purchase_order: row.purchase_order,
				purchase_order_item: row.purchase_order_item,
				item_code: row.item_code,
				qty,
				cbm: lineCbm > 0 ? lineCbm : 0,
				warehouse: row.warehouse,
			});
		});
		if (!lines.length) return frappe.msgprint("Selecciona cantidades para al menos una línea.");
		const selectedBasis = this.wrapper.find("#cp-shipment-allocation-basis").val() || "volume";
		const expenseAccount = this.wrapper.find("#cp-shipment-expense-account").val() || "";
		const charges = [];
		const freightAmount = Number(this.wrapper.find("#cp-shipment-charge-amount").val() || 0);
		if (freightAmount > 0) {
			const freightCharge = {
				charge_type: this.wrapper.find("#cp-shipment-charge-type").val() || "Flete",
				description: this.wrapper.find("#cp-shipment-charge-description").val() || "",
				amount: freightAmount,
				currency: this.wrapper.find("#cp-shipment-charge-currency").val() || "",
				exchange_rate: Number(this.wrapper.find("#cp-shipment-charge-rate").val() || 0),
				allocation_basis: selectedBasis,
				expense_account: expenseAccount,
			};
			if (!freightCharge.currency || freightCharge.exchange_rate <= 0) {
				return frappe.msgprint("Para estimar el flete selecciona una moneda y registra su tasa histórica a la moneda de la empresa.");
			}
			charges.push(freightCharge);
		}
		const bankFeeAmount = Number(this.wrapper.find("#cp-shipment-bank-fee-amount").val() || 0);
		if (bankFeeAmount > 0) {
			const bankCharge = {
				charge_type: "Comisión interbancaria",
				description: this.wrapper.find("#cp-shipment-bank-fee-description").val() || "Comisión interbancaria global",
				amount: bankFeeAmount,
				currency: this.wrapper.find("#cp-shipment-bank-fee-currency").val() || "",
				exchange_rate: Number(this.wrapper.find("#cp-shipment-bank-fee-rate").val() || 0),
				allocation_basis: "value",
				expense_account: expenseAccount,
			};
			if (!bankCharge.currency || bankCharge.exchange_rate <= 0) {
				return frappe.msgprint("Para la comisión interbancaria selecciona una moneda y registra su tasa histórica a la moneda de la empresa.");
			}
			charges.push(bankCharge);
		}
		const totalCbm = Number(this.wrapper.find("#cp-shipment-total-cbm").val() || 0);
		const payload = {
			lines,
			carrier: this.wrapper.find("#cp-shipment-carrier").val() || "",
			tracking_number: this.wrapper.find("#cp-shipment-tracking").val() || "",
			tracking_unavailable_reason: this.wrapper.find("#cp-shipment-tracking-reason").val() || "",
			eta: this.wrapper.find("#cp-shipment-eta").val() || "",
			status: this.wrapper.find("#cp-shipment-status").val() || "Borrador",
			allocation_basis: selectedBasis,
			total_cbm: totalCbm > 0 ? totalCbm : 0,
			charges,
			notes: this.wrapper.find("#cp-shipment-notes").val() || "",
		};
		frappe.call({
			method: "cima_ve.api.purchasing.create_shipment",
			args: { payload: JSON.stringify(payload) },
			freeze: true,
			freeze_message: "Guardando embarque sin mover inventario...",
			callback: (r) => {
				if (!r.message?.ok) return;
				this.wrapper.find("#cp-alert-area").html(`<div class="alert alert-success">Embarque <strong>${frappe.utils.escape_html(r.message.shipment)}</strong> registrado. El stock disponible no cambió.</div>`);
				this.wrapper.find("#cp-shipment-carrier, #cp-shipment-tracking, #cp-shipment-tracking-reason, #cp-shipment-eta, #cp-shipment-notes, #cp-shipment-charge-description, #cp-shipment-bank-fee-description").val("");
				this.wrapper.find("#cp-shipment-charge-amount, #cp-shipment-bank-fee-amount, #cp-shipment-total-cbm").val("0");
				const totalCbmInput = this.wrapper.find("#cp-shipment-total-cbm")[0];
				if (totalCbmInput) totalCbmInput.dataset.manual = "";
				this.wrapper.find("#cp-shipment-status").val("Borrador");
				this.wrapper.find("#cp-shipment-allocation-basis").val("volume");
				this.refreshOpenPurchaseOrderItems();
				this.refreshShipments();
			},
		});
	}

	refreshShipments() {
		if (!this.state.canManagePurchasing || !this.state.purchase.canReadShipments) return;
		frappe.call({
			method: "cima_ve.api.purchasing.get_shipments",
			args: { limit: 100 },
			callback: (r) => {
				this.state.purchase.shipments = r.message || [];
				this.renderShipments();
			},
		});
	}

	renderShipments() {
		const rows = this.state.purchase.shipments || [];
		const tbody = this.wrapper.find("#cp-shipments-tbody");
		if (!rows.length) {
			tbody.html('<tr><td colspan="7" class="text-center text-muted p-3">Todavía no hay embarques registrados.</td></tr>');
			return;
		}
		tbody.html(rows.map((row) => {
			const estimate = row.cost_estimate || {};
			const cur = frappe.utils.escape_html(estimate.currency || "");
			const estimateLines = new Map((estimate.lines || []).map((line) => [line.line_id, line]));
			const items = (row.items || []).map((item) => {
				const cost = estimateLines.get(item.name);
				const lineCbm = Number(item.cbm || cost?.line_cbm || 0);
				const cbmBadge = lineCbm > 0 ? ` · ${lineCbm.toFixed(4)} CBM` : "";
				let breakdown = "";
				if (cost?.unit_landed_cost_estimate !== null && cost?.unit_landed_cost_estimate !== undefined) {
					const parts = [];
					if (Number(cost.unit_cost_base || 0) > 0) parts.push(`Prov. ${Number(cost.unit_cost_base).toFixed(2)}`);
					if (Number(cost.unit_bank_fee || 0) > 0) parts.push(`Comisión ${Number(cost.unit_bank_fee).toFixed(2)}`);
					if (Number(cost.unit_shipping || 0) > 0) parts.push(`Flete ${Number(cost.unit_shipping).toFixed(2)}`);
					if (Number(cost.unit_other_charges || 0) > 0) parts.push(`Otros ${Number(cost.unit_other_charges).toFixed(2)}`);
					const formula = parts.length > 1 ? `${parts.join(" + ")} = ` : "";
					breakdown = `<div class="text-muted" style="margin-left:8px;">${formula}<strong>Costo puesto: ${Number(cost.unit_landed_cost_estimate).toFixed(2)} ${cur}/u</strong></div>`;
				} else if (Number(cost?.unit_freight || 0) > 0) {
					breakdown = `<div class="text-muted" style="margin-left:8px;">Cargos est.: ${Number(cost.unit_freight).toFixed(2)} ${cur}/u</div>`;
				}
				return `<div>${frappe.utils.escape_html(item.purchase_order)} · ${frappe.utils.escape_html(item.item_code)} × ${Number(item.qty || 0)}${cbmBadge}; recibido ${Number(item.received_qty || 0)}, pendiente ${Number(item.qty_pending || 0)}${breakdown}</div>`;
			}).join("");
			const totalCbm = Number(row.total_cbm || estimate.total_cbm || 0);
			const costPerCbm = Number(estimate.cost_per_cbm || 0);
			const cbmSummary = totalCbm > 0
				? `<div class="small text-muted">CBM: <strong>${totalCbm.toFixed(4)}</strong>${costPerCbm > 0 ? ` · ${costPerCbm.toFixed(2)} ${cur}/CBM` : ""}</div>`
				: "";
			const tracking = row.tracking_number ? frappe.utils.escape_html(row.tracking_number) : frappe.utils.escape_html(row.tracking_unavailable_reason || "Sin tracking indicado");
			const warnings = (estimate.warnings || []).map((warning) => frappe.utils.escape_html(warning)).join("<br>");
			const hasPending = (row.items || []).some((item) => Number(item.qty_pending || 0) > 0);
			const costButton = this.state.purchase.canWriteShipments ? `<button type="button" class="btn btn-xs btn-default" data-cost-shipment="${frappe.utils.escape_html(row.name)}">Flete/comisión</button>` : "";
			const receiveButton = this.state.purchase.canReceiveShipments && hasPending ? `<button type="button" class="btn btn-xs btn-success" data-receive-shipment="${frappe.utils.escape_html(row.name)}">Recibir</button>` : "";
			const hasReceived = (row.items || []).some((item) => Number(item.received_qty || 0) > 0);
			const lcvButton = this.state.purchase.canCreateLandedCostVoucher && hasReceived
				? `<button type="button" class="btn btn-xs btn-default" data-create-lcv="${frappe.utils.escape_html(row.name)}">Borrador de valoración</button>`
				: "";
			const updateButton = this.state.purchase.canWriteShipments ? `<button type="button" class="btn btn-xs btn-default" data-edit-shipment="${frappe.utils.escape_html(row.name)}">Actualizar</button>` : "";
			return `<tr>
				<td><strong>${frappe.utils.escape_html(row.name)}</strong></td>
				<td>${frappe.utils.escape_html(row.status || "")}</td>
				<td>${frappe.utils.escape_html(row.receipt_status || "Pendiente")}</td>
				<td>${frappe.utils.escape_html(row.carrier || "—")}<div class="small text-muted">${tracking}</div>${cbmSummary}</td>
				<td>${frappe.utils.escape_html(row.eta || "—")}</td>
				<td class="small">${items || "—"}${warnings ? `<div class="text-warning mt-1">${warnings}</div>` : ""}</td>
				<td><div style="display:flex;flex-wrap:wrap;gap:4px;">${updateButton}${costButton}${receiveButton}${lcvButton}</div></td>
			</tr>`;
		}).join(""));
	}

	openShipmentCostDialog(shipment) {
		const currencies = this.state.purchase.currencies || [];
		const accounts = this.state.purchase.expenseAccounts || [];
		const currencyOptions = currencies.map((currency) => `<option value="${frappe.utils.escape_html(currency)}">${frappe.utils.escape_html(currency)}</option>`).join("");
		const accountOptions = accounts.map((account) => `<option value="${frappe.utils.escape_html(account.name)}">${frappe.utils.escape_html(account.account_name || account.name)}</option>`).join("");
		const renderChargeRow = (charge = {}) => `<tr data-cost-charge-row>
			<td><select class="form-control input-sm" data-cost-charge="charge_type">
				<option ${charge.charge_type === "Flete" ? "selected" : ""}>Flete</option>
				<option ${charge.charge_type === "Comisión interbancaria" ? "selected" : ""}>Comisión interbancaria</option>
				<option ${charge.charge_type === "Aduana" ? "selected" : ""}>Aduana</option>
				<option ${charge.charge_type === "Seguro" ? "selected" : ""}>Seguro</option>
				<option ${charge.charge_type === "Otro" ? "selected" : ""}>Otro</option>
			</select></td>
			<td><select class="form-control input-sm" data-cost-charge="allocation_basis">
				<option value="" ${!charge.allocation_basis ? "selected" : ""}>Automático</option>
				<option value="volume" ${charge.allocation_basis === "volume" ? "selected" : ""}>Volumen (CBM)</option>
				<option value="value" ${charge.allocation_basis === "value" ? "selected" : ""}>Valor compra</option>
				<option value="quantity" ${charge.allocation_basis === "quantity" ? "selected" : ""}>Cantidad</option>
			</select></td>
			<td><input class="form-control input-sm" data-cost-charge="description" value="${frappe.utils.escape_html(charge.description || "")}" /></td>
			<td><input type="number" min="0" step="0.01" class="form-control input-sm" data-cost-charge="amount" value="${Number(charge.amount || 0)}" /></td>
			<td><select class="form-control input-sm" data-cost-charge="currency">${currencyOptions}</select></td>
			<td><input type="number" min="0.000000001" step="0.000001" class="form-control input-sm" data-cost-charge="exchange_rate" value="${Number(charge.exchange_rate || 0)}" /></td>
			<td><select class="form-control input-sm" data-cost-charge="expense_account"><option value="">Sin imputación</option>${accountOptions}</select></td>
			<td><button type="button" class="btn btn-xs btn-danger" data-remove-cost-charge>×</button></td>
		</tr>`;
		const basis = shipment.allocation_basis || "volume";
		const basisOptions = [
			["volume", "Por Volumen (CBM — productos de distinto tamaño)"],
			["value", "Por Valor de compra (FOB)"],
			["quantity", "Por Cantidad (tamaño similar)"],
		].map(([value, label]) => `<option value="${value}" ${basis === value ? "selected" : ""}>${label}</option>`).join("");
		const lineCbmRows = (shipment.items || []).map((line) => `<tr>
			<td>${frappe.utils.escape_html(line.purchase_order)} · <strong>${frappe.utils.escape_html(line.item_code)}</strong> × ${Number(line.qty || 0)}</td>
			<td style="width:175px;">
				<div style="display:flex;gap:4px;align-items:center;">
					<input type="number" min="0" step="0.0001" class="form-control input-sm" data-cost-line-cbm="${frappe.utils.escape_html(line.name)}" value="${Number(line.cbm || 0)}" />
					<button type="button" class="btn btn-xs btn-default" title="Calcular CBM desde cm" data-dialog-calc-cbm="${frappe.utils.escape_html(line.name)}">cm</button>
				</div>
			</td>
		</tr>`).join("");
		const html = `
			<div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;">
				<div class="form-group"><label>Base por defecto del flete</label><select class="form-control" id="cp-cost-basis">${basisOptions}</select></div>
				<div class="form-group"><label>CBM total del flete</label><input type="number" min="0" step="0.0001" class="form-control" id="cp-cost-total-cbm" value="${Number(shipment.total_cbm || 0)}" /></div>
			</div>
			${lineCbmRows ? `<div class="table-responsive mb-2"><table class="table table-bordered table-sm"><thead><tr><th>Línea del embarque</th><th>CBM de la línea</th></tr></thead><tbody>${lineCbmRows}</tbody></table></div>` : ""}
			<p class="small text-muted">En modo <strong>Automático</strong>, <em>Comisión interbancaria</em> se reparte por Valor de compra y el resto de cargos usa la base del flete. La tasa histórica se conserva intacta.</p>
			<div class="table-responsive"><table class="table table-bordered table-sm"><thead><tr><th>Tipo</th><th>Reparto</th><th>Descripción</th><th>Monto</th><th>Moneda</th><th>Tasa</th><th>Cuenta de gasto</th><th></th></tr></thead><tbody id="cp-cost-charge-tbody"></tbody></table></div>
			<div style="display:flex;gap:6px;">
				<button type="button" class="btn btn-xs btn-default" id="cp-add-cost-charge">+ Agregar flete / cargo</button>
				<button type="button" class="btn btn-xs btn-default" id="cp-add-bank-fee-charge">+ Agregar comisión interbancaria</button>
			</div>`;
		const dialog = new frappe.ui.Dialog({
			title: `Flete, CBM y comisión · ${shipment.name}`,
			size: "extra-large",
			fields: [{ fieldtype: "HTML", fieldname: "cost_editor", options: html }],
			primary_action_label: "Guardar costos y CBM",
			primary_action: () => {
				const charges = [];
				dialog.$wrapper.find("[data-cost-charge-row]").each((_, tr) => {
					const values = {};
					$(tr).find("[data-cost-charge]").each((__, input) => {
						values[$(input).attr("data-cost-charge")] = $(input).val();
					});
					const amount = Number(values.amount || 0);
					if (amount > 0) charges.push({ ...values, amount, exchange_rate: Number(values.exchange_rate || 0) });
				});
				if (charges.some((charge) => !charge.currency || charge.exchange_rate <= 0)) {
					return frappe.msgprint("Cada cargo debe tener moneda y tasa histórica mayor a cero.");
				}
				const lineCbms = {};
				dialog.$wrapper.find("[data-cost-line-cbm]").each((_, input) => {
					lineCbms[$(input).attr("data-cost-line-cbm")] = Number($(input).val() || 0);
				});
				const totalCbm = Number(dialog.$wrapper.find("#cp-cost-total-cbm").val() || 0);
				frappe.call({
					method: "cima_ve.api.purchasing.update_shipment_costs",
					args: {
						shipment: shipment.name,
						charges: JSON.stringify(charges),
						allocation_basis: dialog.$wrapper.find("#cp-cost-basis").val(),
						total_cbm: totalCbm,
						line_cbms: JSON.stringify(lineCbms),
					},
					freeze: true,
					callback: (r) => {
						if (!r.message?.ok) return;
						dialog.hide();
						this.wrapper.find("#cp-alert-area").html('<div class="alert alert-success">Costos y CBM actualizados; el costo puesto estimado fue recalculado.</div>');
						this.refreshShipments();
					},
				});
			},
		});
		dialog.show();
		const tbody = dialog.$wrapper.find("#cp-cost-charge-tbody");
		const existingCharges = shipment.charges || [];
		const appendCharge = (charge = {}) => {
			tbody.append(renderChargeRow(charge));
			const row = tbody.find("[data-cost-charge-row]").last();
			const currency = charge.currency || this.state.purchase.companyCurrency || "USD";
			row.find('[data-cost-charge="currency"]').val(currency);
			row.find('[data-cost-charge="expense_account"]').val(charge.expense_account || "");
			const exchangeRate = charge.exchange_rate || (currency === this.state.purchase.companyCurrency ? 1 : "");
			row.find('[data-cost-charge="exchange_rate"]').val(exchangeRate);
		};
		(existingCharges.length ? existingCharges : [{ charge_type: "Flete", currency: this.state.purchase.companyCurrency }]).forEach(appendCharge);
		dialog.$wrapper.on("click", "#cp-add-cost-charge", () => appendCharge({ charge_type: "Flete", currency: this.state.purchase.companyCurrency }));
		dialog.$wrapper.on("click", "#cp-add-bank-fee-charge", () => appendCharge({ charge_type: "Comisión interbancaria", allocation_basis: "value", description: "Comisión interbancaria global", currency: this.state.purchase.companyCurrency }));
		dialog.$wrapper.on("click", "[data-remove-cost-charge]", (e) => $(e.currentTarget).closest("tr").remove());
		dialog.$wrapper.on("click", "[data-dialog-calc-cbm]", (e) => {
			const lineId = $(e.currentTarget).attr("data-dialog-calc-cbm");
			const input = dialog.$wrapper.find(`[data-cost-line-cbm="${lineId}"]`);
			this.openCbmCalculatorDialog((cbm) => {
				input.val(cbm);
				let sum = 0;
				dialog.$wrapper.find("[data-cost-line-cbm]").each((_, el) => { sum += Number($(el).val() || 0); });
				if (sum > 0) dialog.$wrapper.find("#cp-cost-total-cbm").val(Number(sum.toFixed(6)));
			});
		});
	}

	openShipmentReceiptDialog(shipment) {
		const pendingLines = (shipment.items || []).filter((line) => Number(line.qty_pending || 0) > 0);
		if (!pendingLines.length) return frappe.msgprint("Este embarque ya no tiene cantidades pendientes de recepción.");
		const html = `<p class="small text-muted">Al confirmar se enviará una Purchase Receipt por orden de compra y ERPNext actualizará el inventario recibido. El tracking del transporte no se cambiará.</p>
			<div class="table-responsive"><table class="table table-bordered table-sm"><thead><tr><th>Orden</th><th>Artículo</th><th>Pendiente en almacén</th><th>Cantidad de esta recepción</th></tr></thead><tbody>
			${pendingLines.map((line) => `<tr><td>${frappe.utils.escape_html(line.purchase_order)}</td><td>${frappe.utils.escape_html(line.item_code)}</td><td>${Number(line.qty_pending)}</td><td><input type="number" min="0" max="${Number(line.qty_pending)}" step="0.0001" class="form-control input-sm" data-receipt-line="${frappe.utils.escape_html(line.name)}" value="0" /></td></tr>`).join("")}
			</tbody></table></div>`;
		const dialog = new frappe.ui.Dialog({
			title: `Recepción de almacén · ${shipment.name}`,
			fields: [{ fieldtype: "HTML", fieldname: "receipt_lines", options: html }],
			primary_action_label: "Confirmar recepción",
			primary_action: () => {
				const lines = [];
				dialog.$wrapper.find("[data-receipt-line]").each((_, input) => {
					const qty = Number(input.value || 0);
					if (qty > 0) lines.push({ shipment_line: input.dataset.receiptLine, qty });
				});
				if (!lines.length) return frappe.msgprint("Indica al menos una cantidad recibida.");
				const requestIds = this.state.purchase.receiptRequestIds;
				requestIds[shipment.name] = requestIds[shipment.name] || this.newReceiptRequestId();
				frappe.call({
					method: "cima_ve.api.purchasing.receive_shipment",
					args: { shipment: shipment.name, request_id: requestIds[shipment.name], lines: JSON.stringify(lines) },
					freeze: true,
					freeze_message: "Registrando Purchase Receipt y actualizando inventario...",
					callback: (r) => {
						if (!r.message?.ok) return;
						delete requestIds[shipment.name];
						dialog.hide();
						const receipts = (r.message.purchase_receipts || []).map((name) => frappe.utils.escape_html(name)).join(", ");
						this.wrapper.find("#cp-alert-area").html(`<div class="alert alert-success">Recepción guardada${receipts ? `: ${receipts}` : ""}. Estado de recepción: ${frappe.utils.escape_html(r.message.receipt_status || "actualizada")}.</div>`);
						this.refreshOpenPurchaseOrderItems();
						this.refreshShipments();
					},
				});
			},
		});
		dialog.show();
	}

	createLandedCostVoucherDraft(shipment) {
		frappe.confirm(
			"Se preparará un Landed Cost Voucher en borrador con reparto manual por línea. No se enviará ni cambiará la valoración hasta que administración lo revise y lo envíe en ERPNext.",
			() => frappe.call({
				method: "cima_ve.api.purchasing.create_landed_cost_voucher_draft",
				args: { shipment: shipment.name },
				freeze: true,
				freeze_message: "Conciliando cargos y recepciones...",
				callback: (r) => {
					if (r.message?.estimate_only) {
						this.wrapper.find("#cp-alert-area").html(`<div class="alert alert-warning">${frappe.utils.escape_html(r.message.warning || "El esquema no permite reparto manual exacto; se conserva solo la estimación.")}</div>`);
						return;
					}
					if (!r.message?.ok) return;
					const name = frappe.utils.escape_html(r.message.landed_cost_voucher);
					const warnings = (r.message.warnings || []).map((warning) => frappe.utils.escape_html(warning)).join("<br>");
					const reused = r.message.reused ? "Ya existe el comprobante vinculado." : "Borrador creado; no se ha contabilizado la valoración.";
					this.wrapper.find("#cp-alert-area").html(`<div class="alert alert-info">${reused} <button type="button" class="btn btn-xs btn-default" data-open-lcv="${name}">Abrir ${name}</button>${warnings ? `<div class="text-warning mt-2">${warnings}</div>` : ""}</div>`);
					this.refreshShipments();
				},
			}),
		);
	}

	newReceiptRequestId() {
		if (window.crypto?.randomUUID) return window.crypto.randomUUID().replace(/-/g, "");
		return `${Date.now().toString(36)}${Math.random().toString(36).slice(2)}${Math.random().toString(36).slice(2)}`;
	}

	openSupplierDialog() {
		const purchase = this.state.purchase;
		const dialog = new frappe.ui.Dialog({
			title: "Registrar proveedor",
			fields: [
				{ label: "Nombre del proveedor", fieldname: "supplier_name", fieldtype: "Data", reqd: 1 },
				{ label: "Tipo", fieldname: "supplier_type", fieldtype: "Select", options: "Company\nIndividual", default: "Company", reqd: 1 },
				{ label: "Grupo", fieldname: "supplier_group", fieldtype: "Link", options: "Supplier Group", reqd: 1 },
				{ label: "País", fieldname: "country", fieldtype: "Link", options: "Country", reqd: 1 },
				{ label: "Moneda de compra", fieldname: "currency", fieldtype: "Link", options: "Currency", default: "USD", reqd: 1 },
				{ label: "Correo", fieldname: "email", fieldtype: "Data" },
				{ label: "Teléfono", fieldname: "phone", fieldtype: "Data" },
				{ label: "Condiciones de pago (plantilla o nota)", fieldname: "payment_terms", fieldtype: "Data" },
			],
			primary_action_label: "Guardar proveedor",
			primary_action: (values) => {
				frappe.call({
					method: "cima_ve.api.purchasing.create_supplier",
					args: { payload: JSON.stringify(values) },
					freeze: true,
					callback: (r) => {
						if (!r.message?.ok) return;
						dialog.hide();
						frappe.show_alert({ message: "Proveedor registrado", indicator: "green" });
						purchase.loaded = false;
						this.loadPurchasingBootstrap(r.message.supplier);
					},
				});
			},
		});
		dialog.show();
	}

	showSupplierHistory() {
		const supplier = this.wrapper.find("#cp-purchase-supplier").val();
		if (!supplier) return frappe.msgprint("Selecciona un proveedor para consultar su historial.");
		frappe.call({
			method: "cima_ve.api.purchasing.get_supplier_history",
			args: { supplier },
			freeze: true,
			callback: (r) => {
				if (!r.message) return;
				const history = r.message;
				const table = (title, rows, columns) => `<h5>${title}</h5>${rows.length ? `<div class="table-responsive"><table class="table table-bordered table-sm"><thead><tr>${columns.map((col) => `<th>${col.label}</th>`).join("")}</tr></thead><tbody>${rows.map((row) => `<tr>${columns.map((col) => `<td>${frappe.utils.escape_html(String(row[col.key] ?? "—"))}</td>`).join("")}</tr>`).join("")}</tbody></table></div>` : '<p class="small text-muted">Sin documentos.</p>'}`;
				const contactSummary = (history.contacts || []).map((contact) => [contact.first_name, contact.email_id, contact.mobile_no].filter(Boolean).map((value) => frappe.utils.escape_html(String(value))).join(" · ")).join("<br>") || "Sin contactos registrados";
				const html = `<div style="max-height:65vh;overflow:auto;"><p><strong>${frappe.utils.escape_html(history.supplier_name)}</strong></p>
					<p class="small text-muted">${frappe.utils.escape_html(history.supplier_group || "")} · ${frappe.utils.escape_html(history.country || "")} · ${frappe.utils.escape_html(history.default_currency || "")}<br>Condiciones: ${frappe.utils.escape_html(history.payment_terms || "Sin registrar")}<br>${contactSummary}</p>
					${table("Órdenes de compra", history.orders || [], [{ key: "name", label: "Orden" }, { key: "transaction_date", label: "Fecha" }, { key: "status", label: "Estado" }, { key: "grand_total", label: "Total" }, { key: "currency", label: "Moneda" }])}
					${table("Recepciones", history.receipts || [], [{ key: "name", label: "Recepción" }, { key: "posting_date", label: "Fecha" }, { key: "status", label: "Estado" }, { key: "grand_total", label: "Total" }, { key: "currency", label: "Moneda" }])}
					${table("Facturas registradas", history.invoices || [], [{ key: "name", label: "Factura" }, { key: "posting_date", label: "Fecha" }, { key: "status", label: "Estado" }, { key: "grand_total", label: "Total" }, { key: "currency", label: "Moneda" }])}
					${table("Productos recibidos", history.products || [], [{ key: "item_code", label: "SKU" }, { key: "item_name", label: "Producto" }, { key: "received_qty", label: "Cantidad recibida" }, { key: "receipt_line_count", label: "Líneas recibidas" }])}
					<h5>Ventas globales de esos productos</h5><p class="small text-muted">${frappe.utils.escape_html(history.sales_note || "")}</p>
					${table("Desempeño comercial no atribuido al proveedor", history.product_sales || [], [{ key: "company", label: "Empresa" }, { key: "currency", label: "Moneda base" }, { key: "item_code", label: "SKU" }, { key: "qty", label: "Unidades netas" }, { key: "net_amount", label: "Venta neta" }])}</div>`;
				const dialog = new frappe.ui.Dialog({ title: `Historial · ${history.supplier_name}`, fields: [{ fieldtype: "HTML", fieldname: "history", options: html }], primary_action_label: "Cerrar", primary_action: () => dialog.hide() });
				dialog.show();
			},
		});
	}

	openShipmentDialog(shipment) {
		const dialog = new frappe.ui.Dialog({
			title: `Actualizar ${shipment.name}`,
			fields: [
				{ label: "Estado", fieldname: "status", fieldtype: "Select", options: "Borrador\nEn tránsito\nLlegado a puerto\nEn aduana\nEn destino\nIncidente", default: shipment.status, reqd: 1 },
				{ label: "Empresa naviera / Transportista", fieldname: "carrier", fieldtype: "Data", default: shipment.carrier || "" },
				{ label: "CBM total del flete", fieldname: "total_cbm", fieldtype: "Float", default: Number(shipment.total_cbm || 0) },
				{ label: "Número de tracking", fieldname: "tracking_number", fieldtype: "Data", default: shipment.tracking_number || "" },
				{ label: "Motivo si no hay tracking", fieldname: "tracking_unavailable_reason", fieldtype: "Data", default: shipment.tracking_unavailable_reason || "" },
				{ label: "Llegada estimada (ETA)", fieldname: "eta", fieldtype: "Date", default: shipment.eta || "" },
				{ label: "Notas internas", fieldname: "notes", fieldtype: "Small Text", default: shipment.notes || "" },
			],
			primary_action_label: "Guardar seguimiento",
			primary_action: (values) => {
				frappe.call({
					method: "cima_ve.api.purchasing.update_shipment",
					args: { shipment: shipment.name, ...values },
					freeze: true,
					callback: (r) => {
						if (!r.message?.ok) return;
						dialog.hide();
						this.refreshShipments();
					},
				});
			},
		});
		dialog.show();
	}

	loadProducts(query) {
		const warehouse = this.wrapper.find("#cp-batch-warehouse").val() || this.state.bootstrap.default_warehouse || "";
		frappe.call({
			method: "cima_ve.api.products.search_products_for_batch",
			args: { query: query || "", warehouse, limit: 80 },
			callback: (r) => {
				this.state.products = r.message || [];
				this.renderBatchSearchResults();
				this.renderCatalogTable();
			},
		});
	}

	async submitNewProduct() {
		if (this.state.reviewingProduct) return;
		const root = this.wrapper;
		const itemName = (root.find("#cp-new-name").val() || "").trim();
		if (!itemName) {
			frappe.msgprint("Ingresa el nombre del producto.");
			return;
		}
		const payload = {
			item_name: itemName,
			item_code: (root.find("#cp-new-code").val() || "").trim(),
			item_group: root.find("#cp-new-group").val() || "Products",
			stock_uom: root.find("#cp-new-uom").val() || "Nos",
			warehouse: root.find("#cp-new-warehouse").val() || "",
			cost_rate: root.find("#cp-new-cost").val() || 0,
			detal_price: root.find("#cp-new-detal").val() || 0,
			mayor_price: root.find("#cp-new-mayor").val() || 0,
			initial_qty: root.find("#cp-new-qty").val() || 0,
			description: (root.find("#cp-new-desc").val() || "").trim(),
			show_in_website: root.find("#cp-new-web").is(":checked") ? 1 : 0,
		};
		const image = this.state.newImage;
		this.state.reviewingProduct = true;
		try {
			const r = await frappe.call({
				method: "cima_ve.api.products.preview_quick_product",
				args: { product: JSON.stringify(payload) },
				freeze: true,
				freeze_message: "Validando producto y código SKU...",
			});
			if (r.message) this.reviewNewProduct(r.message, image);
		} catch {
			// Frappe muestra los errores de validación del servidor.
		} finally {
			this.state.reviewingProduct = false;
		}
	}

	reviewNewProduct(product, image) {
		const b = this.state.bootstrap;
		const rows = [
			["Producto", product.item_name], ["SKU", product.item_code], ["Descripción", product.description],
			["Categoría", product.item_group], ["Unidad", product.stock_uom], ["Costo unitario (USD)", product.cost_rate],
			["Precio Detal (USD)", product.detal_price > 0 && b.detal_price_list ? product.detal_price : "Sin registro de precio"],
			["Precio Mayor (USD)", product.mayor_price > 0 && b.mayor_price_list ? product.mayor_price : "Sin registro de precio"],
			["Cantidad inicial", product.initial_qty], ["Almacén", product.initial_qty > 0 ? product.warehouse : "Sin entrada de stock"],
			["Marcado para la web", product.show_in_website ? "Sí" : "No"], ["Imagen", image.fileName || "Sin imagen"],
		].map(([label, value]) => `<tr><th scope="row">${label}</th><td>${frappe.utils.escape_html(String(value))}</td></tr>`).join("");
		let approved = false;
		const dialog = new frappe.ui.Dialog({
			title: "Confirmar nuevo producto",
			fields: [{ fieldtype: "HTML", fieldname: "review", options: `
				<p>Revisa los valores que se guardarán en ERPNext.</p>
				<div style="overflow:auto; max-height:55vh;" tabindex="0">
					<table class="table table-bordered table-sm"><thead><tr><th>Campo</th><th>Valor</th></tr></thead><tbody>${rows}</tbody></table>
				</div>` }],
			secondary_action_label: "Cancelar",
			secondary_action: () => dialog.hide(),
			primary_action_label: "Confirmar y crear producto",
			primary_action: () => {
				if (approved) return;
				approved = true;
				dialog.hide();
				this.createNewProduct({
					...product,
					show_in_website: Number(product.show_in_website),
					image_file_name: image.fileName || "",
					image_data_base64: image.base64 || "",
				});
			},
		});
		dialog.show();
	}

	createNewProduct(payload) {
		const root = this.wrapper;
		frappe.call({
			method: "cima_ve.api.products.create_quick_product",
			args: payload,
			freeze: true,
			freeze_message: "Guardando producto...",
			callback: (r) => {
				if (!r.message || !r.message.ok) return;
				const res = r.message;
				root.find("#cp-alert-area").html(`
					<div class="alert alert-success">
						Producto <strong>${frappe.utils.escape_html(res.item_name)}</strong> (${frappe.utils.escape_html(res.item_code)}) creado correctamente.
						${res.stock_entry ? ` Entrada de inventario: <strong>${frappe.utils.escape_html(res.stock_entry)}</strong>.` : ""}
					</div>
				`);
				root.find("#cp-new-name, #cp-new-code, #cp-new-cost, #cp-new-detal, #cp-new-mayor, #cp-new-desc, #cp-new-image").val("");
				root.find("#cp-new-qty").val("0");
				root.find("#cp-new-detal-bs, #cp-new-mayor-bs").text("");
				root.find("#cp-new-img-preview").html("Sin imagen");
				this.state.newImage = { fileName: "", base64: "" };
			},
		});
	}

	renderBatchSearchResults() {
		const container = this.wrapper.find("#cp-batch-search-results");
		if (!this.state.products.length) {
			container.html(`<div class="text-muted text-center p-3">No se encontraron productos.</div>`);
			return;
		}
		container.html(
			this.state.products
				.map(
					(p) => `
				<div style="display:flex;justify-content:space-between;align-items:center;padding:8px;border-bottom:1px solid #e2e8f0;gap:8px;">
					<div>
						<div><strong>${frappe.utils.escape_html(p.item_name)}</strong></div>
						<div class="small text-muted">${frappe.utils.escape_html(p.item_code)} · Stock: <strong>${Number(p.stock_qty || 0)}</strong> · Detal: $${Number(p.detal_price || 0).toFixed(2)}</div>
					</div>
					<button type="button" class="btn btn-xs btn-primary" data-add-batch="${frappe.utils.escape_html(p.item_code)}">+ Agregar</button>
				</div>`
				)
				.join("")
		);
	}

	addProductToBatch(prod) {
		const existing = this.state.batchItems.find((b) => b.item_code === prod.item_code);
		if (existing) {
			existing.qty = Number(existing.qty || 0) + 1;
		} else {
			const baseCost = Number(prod.valuation_rate || prod.last_purchase_rate || 0);
			this.state.batchItems.push({
				item_code: prod.item_code,
				item_name: prod.item_name,
				qty: 1,
				incoming_rate: baseCost,
				detal_price: Number(prod.detal_price || 0) || "",
				mayor_price: Number(prod.mayor_price || 0) || "",
			});
		}
		this.renderBatchTable();
	}

	renderBatchTable() {
		const tbody = this.wrapper.find("#cp-batch-tbody");
		if (!this.state.batchItems.length) {
			tbody.html(`<tr><td colspan="6" class="text-center text-muted p-3">Busca y agrega productos desde la columna izquierda.</td></tr>`);
			this.updateBatchSummary();
			return;
		}
		tbody.html(
			this.state.batchItems
				.map(
					(row, idx) => `
				<tr>
					<td>
						<strong>${frappe.utils.escape_html(row.item_name)}</strong>
						<div class="small text-muted">${frappe.utils.escape_html(row.item_code)}</div>
					</td>
					<td><input type="number" min="1" step="1" class="form-control input-sm" data-batch-idx="${idx}" data-batch-field="qty" value="${row.qty}" /></td>
					<td><input type="number" min="0" step="0.01" class="form-control input-sm" data-batch-idx="${idx}" data-batch-field="incoming_rate" value="${row.incoming_rate}" /></td>
					<td><input type="number" min="0" step="0.01" class="form-control input-sm" data-batch-idx="${idx}" data-batch-field="detal_price" value="${row.detal_price}" /></td>
					<td><input type="number" min="0" step="0.01" class="form-control input-sm" data-batch-idx="${idx}" data-batch-field="mayor_price" value="${row.mayor_price}" /></td>
					<td class="text-center"><button type="button" class="btn btn-xs btn-danger" data-remove-batch="${idx}">✕</button></td>
				</tr>`
				)
				.join("")
		);
		this.updateBatchSummary();
	}

	updateBatchSummary() {
		const count = this.state.batchItems.length;
		const totalQty = this.state.batchItems.reduce((acc, r) => acc + Number(r.qty || 0), 0);
		const totalCost = this.state.batchItems.reduce((acc, r) => acc + Number(r.qty || 0) * Number(r.incoming_rate || 0), 0);
		this.wrapper.find("#cp-batch-summary").text(
			`${count} producto(s) · ${totalQty} unidades · Costo total lote: $${totalCost.toFixed(2)}`
		);
	}

	submitBatch() {
		if (!this.state.batchItems.length) {
			frappe.msgprint("Agrega al menos un producto al lote.");
			return;
		}
		const warehouse = this.wrapper.find("#cp-batch-warehouse").val() || "";
		const reference = (this.wrapper.find("#cp-batch-ref").val() || "").trim();
		frappe.call({
			method: "cima_ve.api.products.add_stock_batch",
			args: {
				items: JSON.stringify(this.state.batchItems),
				warehouse,
				reference,
			},
			freeze: true,
			freeze_message: "Registrando entrada de lote...",
			callback: (r) => {
				if (!r.message || !r.message.ok) return;
				const res = r.message;
				this.wrapper.find("#cp-alert-area").html(`
					<div class="alert alert-success">
						Lote registrado correctamente (<strong>${frappe.utils.escape_html(res.stock_entry)}</strong>):
						${res.items_count} producto(s), ${res.total_qty} unidades, costo total $${Number(res.total_cost || 0).toFixed(2)}.
					</div>
				`);
				this.state.batchItems = [];
				this.wrapper.find("#cp-batch-ref").val("");
				this.renderBatchTable();
				this.loadProducts(this.wrapper.find("#cp-batch-search").val() || "");
			},
		});
	}

	renderCatalogTable() {
		const tbody = this.wrapper.find("#cp-cat-tbody");
		if (!this.state.products.length) {
			tbody.html(`<tr><td colspan="8" class="text-center text-muted p-3">Sin productos para mostrar.</td></tr>`);
			return;
		}
		tbody.html(
			this.state.products
				.map((p) => {
					const imgCell = p.website_image
						? `<img src="${encodeURI(p.website_image)}" class="cima-cp-thumb" alt="Foto" />`
						: `<span class="label label-default" style="font-size:10px;">Sin foto</span>`;
					return `
						<tr>
							<td class="text-center">${imgCell}</td>
							<td><strong>${frappe.utils.escape_html(p.item_name)}</strong><div class="small text-muted">${frappe.utils.escape_html(p.item_code)}</div></td>
							<td class="small">${frappe.utils.escape_html(p.item_group || "")}</td>
							<td class="text-right"><strong>${Number(p.stock_qty || 0)}</strong></td>
							<td class="text-right">$${Number(p.valuation_rate || 0).toFixed(2)}</td>
							<td class="text-right">$${Number(p.detal_price || 0).toFixed(2)}</td>
							<td class="text-right">$${Number(p.mayor_price || 0).toFixed(2)}</td>
							<td><button type="button" class="btn btn-xs btn-primary" data-edit-product="${frappe.utils.escape_html(p.item_code)}">Editar</button></td>
						</tr>
					`;
				})
				.join("")
		);
	}

	openQuickEditDialog(prod) {
		const d = new frappe.ui.Dialog({
			title: `Editar ${prod.item_name}`,
			fields: [
				{
					label: "Costo Unitario ($ USD)",
					fieldname: "cost_rate",
					fieldtype: "Float",
					default: Number(prod.valuation_rate || 0),
				},
				{
					label: "Precio Detal ($ USD)",
					fieldname: "detal_price",
					fieldtype: "Float",
					default: Number(prod.detal_price || 0),
				},
				{
					label: "Precio Mayor ($ USD)",
					fieldname: "mayor_price",
					fieldtype: "Float",
					default: Number(prod.mayor_price || 0),
				},
				{
					fieldtype: "HTML",
					fieldname: "img_box",
					options: `
						<div class="form-group">
							<label class="control-label small">Nueva Imagen (opcional)</label>
							<input type="file" id="cp-edit-image" class="form-control input-sm" accept="image/*" />
						</div>
					`,
				},
			],
			primary_action_label: "Guardar Cambios",
			primary_action: async (values) => {
				const fileInput = d.$wrapper.find("#cp-edit-image")[0];
				const file = fileInput && fileInput.files && fileInput.files[0];
				let fileName = "";
				let b64 = "";
				if (file) {
					fileName = file.name;
					b64 = await this.readFileAsDataUrl(file);
				}
				frappe.call({
					method: "cima_ve.api.products.update_product_quick_details",
					args: {
						item_code: prod.item_code,
						cost_rate: values.cost_rate,
						detal_price: values.detal_price,
						mayor_price: values.mayor_price,
						image_file_name: fileName,
						image_data_base64: b64,
					},
					freeze: true,
					freeze_message: "Actualizando producto...",
					callback: (r) => {
						if (r.message && r.message.ok) {
							d.hide();
							frappe.show_alert({ message: "Producto actualizado", indicator: "green" });
							this.loadProducts(this.wrapper.find("#cp-cat-search").val() || "");
						}
					},
				});
			},
		});
		d.show();
	}
}
