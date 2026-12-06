(function () {
	if (window.CimaViewer) return;

	const STYLE_ID = "cima-media-viewer-styles";
	const OVERLAY_ID = "cima-media-viewer-overlay";

	function injectStyles() {
		if (document.getElementById(STYLE_ID)) return;
		const style = document.createElement("style");
		style.id = STYLE_ID;
		style.textContent = `
			#${OVERLAY_ID} {
				position: fixed;
				inset: 0;
				z-index: 99999;
				background: rgba(15, 23, 42, 0.92);
				display: flex;
				flex-direction: column;
				width: 100vw;
				height: 100dvh;
				height: 100vh;
				overflow: hidden;
				-webkit-font-smoothing: antialiased;
			}
			.cima-mv-bar {
				flex: 0 0 auto;
				background: #0f172a;
				color: #fff;
				border-bottom: 3px solid #06c686;
				padding: max(10px, env(safe-area-inset-top)) max(12px, env(safe-area-inset-right)) 10px max(12px, env(safe-area-inset-left));
				display: flex;
				align-items: center;
				justify-content: space-between;
				gap: 8px;
				flex-wrap: wrap;
			}
			.cima-mv-title {
				font-size: 14px;
				font-weight: 700;
				color: #f8fafc;
				white-space: nowrap;
				overflow: hidden;
				text-overflow: ellipsis;
				max-width: 48vw;
			}
			.cima-mv-actions {
				display: flex;
				align-items: center;
				gap: 6px;
				flex-wrap: wrap;
				margin-left: auto;
			}
			.cima-mv-btn {
				appearance: none;
				border: none;
				border-radius: 8px;
				min-height: 38px;
				padding: 7px 12px;
				font-size: 13px;
				font-weight: 700;
				cursor: pointer;
				display: inline-flex;
				align-items: center;
				justify-content: center;
				gap: 5px;
				line-height: 1.1;
				transition: opacity 0.15s ease;
			}
			.cima-mv-btn:disabled {
				opacity: 0.6;
				cursor: wait;
			}
			.cima-mv-btn-download {
				background: #10b981;
				color: #052e16;
			}
			.cima-mv-btn-share {
				background: #2563eb;
				color: #fff;
			}
			.cima-mv-btn-secondary {
				background: #334155;
				color: #f8fafc;
			}
			.cima-mv-btn-close {
				background: #dc2626;
				color: #fff;
				padding: 7px 14px;
			}
			.cima-mv-body {
				flex: 1 1 auto;
				min-height: 0;
				overflow: auto;
				-webkit-overflow-scrolling: touch;
				display: flex;
				flex-direction: column;
				align-items: center;
				justify-content: flex-start;
				padding: 12px;
				padding-bottom: max(16px, env(safe-area-inset-bottom));
			}
			.cima-mv-body.is-doc {
				padding: 0;
				background: #e2e8f0;
			}
			.cima-mv-img-wrap {
				width: 100%;
				min-height: 100%;
				display: flex;
				align-items: center;
				justify-content: center;
			}
			.cima-mv-img {
				max-width: 100%;
				max-height: calc(100vh - 96px);
				object-fit: contain;
				border-radius: 8px;
				box-shadow: 0 12px 32px rgba(0, 0, 0, 0.45);
				background: #fff;
				transition: transform 0.18s ease;
				transform-origin: center center;
			}
			.cima-mv-img.is-zoomed {
				max-width: none;
				max-height: none;
				width: auto;
				cursor: zoom-out;
			}
			.cima-mv-iframe {
				width: 100%;
				height: 100%;
				border: none;
				background: #fff;
				flex: 1 1 auto;
			}
			.cima-mv-status {
				color: #e2e8f0;
				font-size: 14px;
				padding: 36px 16px;
				text-align: center;
			}
			.cima-mv-mobile-pdf-banner {
				width: 100%;
				background: #1e293b;
				color: #e2e8f0;
				padding: 10px 14px;
				font-size: 12.5px;
				text-align: center;
				border-bottom: 1px solid #334155;
			}
			@media (max-width: 640px) {
				.cima-mv-title {
					max-width: 100%;
					width: 100%;
					font-size: 13px;
				}
				.cima-mv-actions {
					width: 100%;
					justify-content: flex-end;
				}
				.cima-mv-btn {
					font-size: 12.5px;
					padding: 7px 10px;
				}
			}
		`;
		document.head.appendChild(style);
	}

	function escapeHtml(str) {
		return String(str || "")
			.replace(/&/g, "&amp;")
			.replace(/</g, "&lt;")
			.replace(/>/g, "&gt;")
			.replace(/"/g, "&quot;")
			.replace(/'/g, "&#39;");
	}

	function sanitizeUrl(url) {
		const href = String(url || "").trim();
		const isLocal = href.startsWith("/") && !href.startsWith("//") && !href.includes("\\");
		const isHttp = /^https?:\/\/[^\\/?#\s]+(?:[/?#][^\s]*)?$/i.test(href);
		if (!href || /[\u0000-\u001f\u007f]/.test(href) || (!isLocal && !isHttp)) return "";
		return href;
	}

	function inferFilename(url, fallback, contentDisposition) {
		if (contentDisposition) {
			const utfMatch = /filename\*=UTF-8''([^;\n]+)/i.exec(contentDisposition);
			if (utfMatch && utfMatch[1]) {
				try {
					return decodeURIComponent(utfMatch[1].trim());
				} catch (e) {}
			}
			const stdMatch = /filename="?([^";\n]+)"?/i.exec(contentDisposition);
			if (stdMatch && stdMatch[1]) return stdMatch[1].trim();
		}
		if (fallback) return fallback;
		try {
			const cleanPath = String(url || "").split("?")[0].split("#")[0];
			const seg = cleanPath.substring(cleanPath.lastIndexOf("/") + 1);
			if (seg) return decodeURIComponent(seg);
		} catch (e) {}
		return "archivo_cima";
	}

	function notify(message, indicator) {
		if (window.frappe && typeof frappe.show_alert === "function") {
			frappe.show_alert({ message, indicator: indicator || "blue" });
		}
	}

	async function fetchFileBlob(url, fallbackFilename) {
		const resp = await fetch(url, { credentials: "same-origin" });
		if (!resp.ok) {
			throw new Error(`HTTP ${resp.status}`);
		}
		const blob = await resp.blob();
		const filename = inferFilename(url, fallbackFilename, resp.headers.get("Content-Disposition") || "");
		return { blob, filename };
	}

	function triggerBlobDownload(blob, filename) {
		const blobUrl = URL.createObjectURL(blob);
		const a = document.createElement("a");
		a.href = blobUrl;
		a.download = filename || "archivo_cima";
		a.style.display = "none";
		document.body.appendChild(a);
		a.click();
		setTimeout(() => {
			try {
				document.body.removeChild(a);
				URL.revokeObjectURL(blobUrl);
			} catch (e) {}
		}, 15000);
	}

	async function downloadFile(url, fallbackFilename) {
		const safe = sanitizeUrl(url);
		if (!safe) return;
		notify("Preparando descarga...", "blue");
		try {
			const { blob, filename } = await fetchFileBlob(safe, fallbackFilename);
			triggerBlobDownload(blob, filename);
			notify(`Descargado: ${filename}`, "green");
		} catch (err) {
			notify("No se pudo descargar el archivo. Verifica tu conexión.", "red");
		}
	}

	async function shareBlobOrDownload(blob, filename, title) {
		try {
			const file = new File([blob], filename || "comprobante_cima", {
				type: blob.type || "application/octet-stream",
			});
			if (navigator.share && navigator.canShare && navigator.canShare({ files: [file] })) {
				await navigator.share({
					title: title || filename || "CIMA Electronic",
					files: [file],
				});
				return true;
			}
		} catch (err) {
			if (err && err.name === "AbortError") return false;
		}
		triggerBlobDownload(blob, filename);
		notify(`Descargado: ${filename}`, "green");
		return false;
	}

	let activeCleanup = null;
	let pushedHistory = false;

	function closeOverlay(fromPopState) {
		const existing = document.getElementById(OVERLAY_ID);
		if (existing) existing.remove();
		document.body.style.overflow = "";
		if (typeof activeCleanup === "function") {
			try {
				activeCleanup();
			} catch (e) {}
		}
		activeCleanup = null;
		if (!fromPopState && pushedHistory) {
			pushedHistory = false;
			try {
				if (window.history.state && window.history.state.cimaViewer) {
					window.history.back();
				}
			} catch (e) {}
		} else {
			pushedHistory = false;
		}
	}

	window.addEventListener("popstate", () => {
		if (document.getElementById(OVERLAY_ID)) {
			closeOverlay(true);
		}
	});

	window.addEventListener("keydown", (e) => {
		if (e.key === "Escape" && document.getElementById(OVERLAY_ID)) {
			closeOverlay(false);
		}
	});

	function mountOverlay({ title, bodyClass, buttonsHtml, contentHtml, onMount, onCleanup }) {
		injectStyles();
		closeOverlay(true);

		const overlay = document.createElement("div");
		overlay.id = OVERLAY_ID;
		overlay.setAttribute("role", "dialog");
		overlay.setAttribute("aria-modal", "true");
		overlay.innerHTML = `
			<div class="cima-mv-bar">
				<div class="cima-mv-title" title="${escapeHtml(title)}">${escapeHtml(title)}</div>
				<div class="cima-mv-actions">
					${buttonsHtml || ""}
					<button type="button" class="cima-mv-btn cima-mv-btn-close" data-mv-close="1" aria-label="Cerrar">✕ Cerrar</button>
				</div>
			</div>
			<div class="cima-mv-body ${bodyClass || ""}">
				${contentHtml || ""}
			</div>
		`;

		document.body.appendChild(overlay);
		document.body.style.overflow = "hidden";
		try {
			window.history.pushState({ cimaViewer: true }, "");
			pushedHistory = true;
		} catch (e) {
			pushedHistory = false;
		}
		activeCleanup = onCleanup || null;

		overlay.querySelector("[data-mv-close='1']").addEventListener("click", () => closeOverlay(false));
		if (typeof onMount === "function") onMount(overlay);
		return overlay;
	}

	function openCapture({ url, title = "Comprobante / Capture" }) {
		const safe = sanitizeUrl(url);
		if (!safe) return;
		const cleanPath = safe.split("?")[0].toLowerCase();
		const isPdf = cleanPath.endsWith(".pdf");
		if (isPdf) {
			openPdfUrl({ url: safe, title, filename: inferFilename(safe, "comprobante.pdf") });
			return;
		}

		const canShare = Boolean(navigator.share);
		let cached = null;
		const ensureBlob = async () => {
			if (!cached) cached = await fetchFileBlob(safe, inferFilename(safe, "capture.jpg"));
			return cached;
		};

		const buttonsHtml = `
			<button type="button" class="cima-mv-btn cima-mv-btn-secondary" data-mv-zoom="1">🔍 Zoom</button>
			${canShare ? `<button type="button" class="cima-mv-btn cima-mv-btn-share" data-mv-share="1">📤 Compartir</button>` : ""}
			<button type="button" class="cima-mv-btn cima-mv-btn-download" data-mv-download="1">⬇️ Descargar</button>
		`;
		const contentHtml = `
			<div class="cima-mv-img-wrap" data-mv-backdrop="1">
				<img src="${escapeHtml(safe)}" alt="${escapeHtml(title)}" class="cima-mv-img" />
			</div>
		`;

		mountOverlay({
			title,
			buttonsHtml,
			contentHtml,
			onMount: (overlay) => {
				const img = overlay.querySelector(".cima-mv-img");
				const zoomBtn = overlay.querySelector("[data-mv-zoom='1']");
				const toggleZoom = () => {
					if (!img) return;
					const zoomed = img.classList.toggle("is-zoomed");
					if (zoomBtn) zoomBtn.textContent = zoomed ? "🔍 Ajustar" : "🔍 Zoom";
				};
				if (zoomBtn) zoomBtn.addEventListener("click", toggleZoom);
				if (img) img.addEventListener("click", toggleZoom);

				const wrap = overlay.querySelector("[data-mv-backdrop='1']");
				if (wrap) {
					wrap.addEventListener("click", (e) => {
						if (e.target === wrap) closeOverlay(false);
					});
				}

				const dlBtn = overlay.querySelector("[data-mv-download='1']");
				if (dlBtn) {
					dlBtn.addEventListener("click", async () => {
						dlBtn.disabled = true;
						try {
							const { blob, filename } = await ensureBlob();
							triggerBlobDownload(blob, filename);
							notify(`Descargado: ${filename}`, "green");
						} catch (err) {
							notify("No se pudo descargar el capture.", "red");
						} finally {
							dlBtn.disabled = false;
						}
					});
				}

				const shBtn = overlay.querySelector("[data-mv-share='1']");
				if (shBtn) {
					shBtn.addEventListener("click", async () => {
						shBtn.disabled = true;
						try {
							const { blob, filename } = await ensureBlob();
							await shareBlobOrDownload(blob, filename, title);
						} catch (err) {
							notify("No se pudo compartir el capture.", "red");
						} finally {
							shBtn.disabled = false;
						}
					});
				}
			},
		});
	}

	function openDocument({ title = "Documento", html = "", pdfUrl = "", filename = "Documento_CIMA.pdf" }) {
		const safePdf = sanitizeUrl(pdfUrl);
		const canShare = Boolean(navigator.share) && Boolean(safePdf);
		let cachedPdf = null;
		const ensurePdfBlob = async () => {
			if (!cachedPdf) cachedPdf = await fetchFileBlob(safePdf, filename);
			return cachedPdf;
		};

		const buttonsHtml = `
			${safePdf ? `<button type="button" class="cima-mv-btn cima-mv-btn-download" data-mv-dl-pdf="1">⬇️ Descargar PDF</button>` : ""}
			${canShare ? `<button type="button" class="cima-mv-btn cima-mv-btn-share" data-mv-share-pdf="1">📤 Compartir</button>` : ""}
			<button type="button" class="cima-mv-btn cima-mv-btn-secondary" data-mv-print="1">🖨️ Imprimir</button>
		`;
		const contentHtml = `<iframe class="cima-mv-iframe" title="${escapeHtml(title)}"></iframe>`;

		mountOverlay({
			title,
			bodyClass: "is-doc",
			buttonsHtml,
			contentHtml,
			onMount: (overlay) => {
				const iframe = overlay.querySelector(".cima-mv-iframe");
				if (iframe) {
					iframe.srcdoc = html || "<p style='padding:20px;font-family:sans-serif;'>Sin contenido.</p>";
				}
				const printBtn = overlay.querySelector("[data-mv-print='1']");
				if (printBtn && iframe) {
					printBtn.addEventListener("click", () => {
						try {
							iframe.contentWindow.focus();
							iframe.contentWindow.print();
						} catch (e) {
							window.print();
						}
					});
				}
				const dlBtn = overlay.querySelector("[data-mv-dl-pdf='1']");
				if (dlBtn && safePdf) {
					dlBtn.addEventListener("click", async () => {
						const origTxt = dlBtn.textContent;
						dlBtn.disabled = true;
						dlBtn.textContent = "⏳ Generando PDF...";
						try {
							const { blob, filename: dlName } = await ensurePdfBlob();
							triggerBlobDownload(blob, dlName);
							notify(`PDF descargado: ${dlName}`, "green");
						} catch (err) {
							notify("No se pudo descargar el PDF.", "red");
						} finally {
							dlBtn.disabled = false;
							dlBtn.textContent = origTxt;
						}
					});
				}
				const shBtn = overlay.querySelector("[data-mv-share-pdf='1']");
				if (shBtn && safePdf) {
					shBtn.addEventListener("click", async () => {
						const origTxt = shBtn.textContent;
						shBtn.disabled = true;
						shBtn.textContent = "⏳ Preparando...";
						try {
							const { blob, filename: dlName } = await ensurePdfBlob();
							await shareBlobOrDownload(blob, dlName, title);
						} catch (err) {
							notify("No se pudo compartir el PDF.", "red");
						} finally {
							shBtn.disabled = false;
							shBtn.textContent = origTxt;
						}
					});
				}
			},
		});
	}

	function openPdfUrl({ url, title = "Documento PDF", filename = "Documento_CIMA.pdf" }) {
		const safe = sanitizeUrl(url);
		if (!safe) return;
		const canShare = Boolean(navigator.share);
		let blobUrl = "";
		let cached = null;

		const buttonsHtml = `
			<button type="button" class="cima-mv-btn cima-mv-btn-download" data-mv-dl-pdf="1" disabled>⬇️ Descargar PDF</button>
			${canShare ? `<button type="button" class="cima-mv-btn cima-mv-btn-share" data-mv-share-pdf="1" disabled>📤 Compartir</button>` : ""}
		`;
		const contentHtml = `<div class="cima-mv-status">⏳ Cargando PDF...</div>`;

		mountOverlay({
			title,
			bodyClass: "is-doc",
			buttonsHtml,
			contentHtml,
			onMount: async (overlay) => {
				const body = overlay.querySelector(".cima-mv-body");
				const dlBtn = overlay.querySelector("[data-mv-dl-pdf='1']");
				const shBtn = overlay.querySelector("[data-mv-share-pdf='1']");
				try {
					cached = await fetchFileBlob(safe, filename);
					blobUrl = URL.createObjectURL(cached.blob);
					if (dlBtn) {
						dlBtn.disabled = false;
						dlBtn.addEventListener("click", () => {
							triggerBlobDownload(cached.blob, cached.filename);
							notify(`PDF descargado: ${cached.filename}`, "green");
						});
					}
					if (shBtn) {
						shBtn.disabled = false;
						shBtn.addEventListener("click", () => shareBlobOrDownload(cached.blob, cached.filename, title));
					}
					if (body) {
						body.innerHTML = `
							<div class="cima-mv-mobile-pdf-banner">
								PDF listo: <strong>${escapeHtml(cached.filename)}</strong> — Usa <strong>⬇️ Descargar PDF</strong>${canShare ? " o <strong>📤 Compartir</strong>" : ""} arriba, o toca <strong>✕ Cerrar</strong> para volver al sistema.
							</div>
							<iframe class="cima-mv-iframe" src="${escapeHtml(blobUrl)}" title="${escapeHtml(title)}"></iframe>
						`;
					}
				} catch (err) {
					if (body) {
						body.innerHTML = `<div class="cima-mv-status">No se pudo cargar el PDF. Verifica tu conexión e intenta nuevamente.</div>`;
					}
				}
			},
			onCleanup: () => {
				if (blobUrl) {
					try {
						URL.revokeObjectURL(blobUrl);
					} catch (e) {}
					blobUrl = "";
				}
			},
		});
	}

	// Global delegated listener so any element with data-cima-capture-url or data-cima-pdf-url
	// opens cleanly inside the app without ever trapping mobile PWA users.
	document.addEventListener("click", (e) => {
		const capEl = e.target && e.target.closest ? e.target.closest("[data-cima-capture-url]") : null;
		if (capEl) {
			e.preventDefault();
			openCapture({
				url: capEl.getAttribute("data-cima-capture-url") || capEl.getAttribute("href") || "",
				title: capEl.getAttribute("data-cima-title") || "Capture de Pago",
			});
			return;
		}
		const pdfEl = e.target && e.target.closest ? e.target.closest("[data-cima-pdf-url]") : null;
		if (pdfEl) {
			e.preventDefault();
			openPdfUrl({
				url: pdfEl.getAttribute("data-cima-pdf-url") || pdfEl.getAttribute("href") || "",
				title: pdfEl.getAttribute("data-cima-title") || "Documento PDF",
				filename: pdfEl.getAttribute("data-cima-filename") || "Documento_CIMA.pdf",
			});
		}
	});

	window.CimaViewer = {
		openCapture,
		openDocument,
		openPdfUrl,
		downloadFile,
		close: () => closeOverlay(false),
	};
})();
