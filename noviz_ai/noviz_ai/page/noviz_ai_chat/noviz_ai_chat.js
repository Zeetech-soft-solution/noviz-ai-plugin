// Native desk chat page. This is a thin UI shell only — every real
// decision (what tool to call, what data means, how to phrase the
// answer, and now how a result is RENDERED) happens on the private
// central relay; this file's whole job is collecting a prompt, calling
// the plugin's one whitelisted method, and injecting whatever HTML
// comes back. No entity/tool knowledge here, and — as of this pass —
// no table-building logic here either: the relay sends REAL pre-
// rendered HTML (relayReasoningEngine.ts reusing the same
// rendererRegistry/tableRenderer.ts the single-tenant product's own
// chat already relies on), this file just injects it.

frappe.pages['noviz-ai-chat'].on_page_load = function (wrapper) {
	var page = frappe.ui.make_app_page({
		parent: wrapper,
		title: 'Noviz AI Chat',
		single_column: true,
	});

	new NovizAIChat(page);
};

if (!document.getElementById('noviz-ai-chat-style')) {
	$(`<style id="noviz-ai-chat-style">
		#page-noviz-ai-chat .container { max-width: 100%; }
		#page-noviz-ai-chat .page-head, #page-noviz-ai-chat .page-title { display: none; }

		.noviz-ai-main { display: flex; flex-direction: column; height: calc(100vh - 120px); width: 100%; box-sizing: border-box; padding: 12px var(--padding-md, 15px) 0; }
		.noviz-ai-header {
			display: flex; align-items: center; gap: 10px; padding-bottom: 10px;
			border-bottom: 1px solid var(--border-color, #d1d8dd); margin-bottom: 10px;
		}
		.noviz-ai-logo {
			flex-shrink: 0; display: inline-flex; align-items: center;
			color: #4FBB9C; --icon-stroke: #4FBB9C;
		}
		.noviz-ai-logo .icon { width: 24px; height: 24px; }
		.noviz-ai-header-text h3 { margin: 0; font-size: 16px; }
		.noviz-ai-header-text .noviz-ai-subtitle { font-size: 12px; color: var(--text-muted, #8d99a6); }
		/* The company the chat works in: plain text for a one-company user, a
		   selection when the user may work in several. */
		.noviz-ai-company-select {
			font-size: 12px; color: var(--text-color, #1f272e); background: transparent;
			border: 1px solid var(--border-color, #d1d8dd); border-radius: 6px; padding: 1px 4px; max-width: 260px;
		}

		/* Support: a button in the header switches between the chat and the
		   Support view (New ticket / My tickets), which raises tickets for Noviz
		   support and shows their status and solution. */
		.noviz-ai-view { flex: 1; min-height: 0; display: flex; flex-direction: column; }
		.noviz-ai-view[hidden] { display: none; }
		.noviz-ai-support-toggle { margin-left: auto; }
		.noviz-ai-support { overflow-y: auto; }
		.noviz-ai-support-tabs { display: flex; gap: 4px; border-bottom: 1px solid var(--border-color, #d1d8dd); margin-bottom: 14px; }
		.noviz-ai-support-tabs button {
			background: none; border: none; border-bottom: 2px solid transparent; margin-bottom: -1px;
			padding: 8px 14px; color: var(--text-muted, #8d99a6); font: inherit; cursor: pointer;
		}
		.noviz-ai-support-tabs button.active { color: var(--text-color, #1f272e); border-bottom-color: #1e7a5c; font-weight: 600; }
		.noviz-ai-support-form { display: flex; flex-direction: column; gap: 10px; max-width: 760px; }
		.noviz-ai-support-form label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--text-muted, #8d99a6); }
		.noviz-ai-support-pictures { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; font-size: 12px; }
		.noviz-ai-support-chip {
			display: inline-flex; align-items: center; gap: 4px; padding: 2px 4px 2px 10px;
			border: 1px solid var(--border-color, #d1d8dd); border-radius: 14px; background: var(--control-bg, #f4f5f6);
		}
		.noviz-ai-support-chip button { background: none; border: none; padding: 0 6px; cursor: pointer; color: var(--text-muted, #8d99a6); }
		.noviz-ai-support-error { color: var(--red-600, #c0392b); margin: 0; }
		.noviz-ai-support-ok { color: #1e7a5c; margin: 0 0 10px; }
		.noviz-ai-support-table { width: 100%; border-collapse: collapse; font-size: 13px; }
		.noviz-ai-support-table th, .noviz-ai-support-table td { text-align: left; padding: 8px 10px; border-bottom: 1px solid var(--border-color, #d1d8dd); }
		.noviz-ai-support-table th { color: var(--text-muted, #8d99a6); font-weight: 600; background: var(--control-bg, #f4f5f6); }
		.noviz-ai-support-table tbody tr { cursor: pointer; }
		.noviz-ai-support-table tbody tr:hover, .noviz-ai-support-table tbody tr.active { background: #e8f4ef; }
		.noviz-ai-support-status { display: inline-block; padding: 1px 8px; border-radius: 10px; font-size: 11px; font-weight: 600; background: #eef0f2; }
		.noviz-ai-support-status.open { background: #fff4e0; color: #9a5b00; }
		.noviz-ai-support-status.in_progress { background: #e6f0fb; color: #1d5fa8; }
		.noviz-ai-support-status.resolved { background: #e3f4ec; color: #1e7a5c; }
		.noviz-ai-support-detail {
			margin-top: 14px; padding: 14px; border: 1px solid var(--border-color, #d1d8dd); border-radius: 10px;
			background: var(--fg-color, #fff); display: flex; flex-direction: column; gap: 8px; max-width: 860px;
		}
		.noviz-ai-support-detail h4 { margin: 0; font-size: 14px; display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
		.noviz-ai-support-detail h5 { margin: 6px 0 0; font-size: 12px; color: var(--text-muted, #8d99a6); text-transform: uppercase; letter-spacing: .05em; }
		.noviz-ai-support-text {
			white-space: pre-wrap; word-break: break-word; margin: 0; font: inherit; font-size: 13px;
			padding: 10px 12px; border-radius: 8px; background: var(--control-bg, #f4f5f6);
		}
		.noviz-ai-support-thumbs { display: flex; flex-wrap: wrap; gap: 8px; }
		.noviz-ai-support-thumbs img { width: 140px; height: 100px; object-fit: cover; border-radius: 8px; border: 1px solid var(--border-color, #d1d8dd); }

		.noviz-ai-chat-log { flex: 1; overflow-y: auto; padding: 0; }
		.noviz-ai-chat-msg {
			padding: 10px 14px; border-radius: 10px; margin-bottom: 12px;
			white-space: pre-wrap; box-shadow: 0 1px 2px rgba(0,0,0,0.06);
		}
		/* Same side/alignment as the response — matching Pro's own layout
		   (a plain left-aligned bar for the user's own question, not a
		   right-aligned chat-bubble split). */
		.noviz-ai-chat-msg-user {
			background: var(--control-bg, #f4f5f6); font-weight: 600; max-width: 92%;
		}
		.noviz-ai-chat-msg-assistant {
			background: var(--fg-color, #fff); border: 1px solid var(--border-color, #e2e8e4);
			max-width: 92%;
		}
		.noviz-ai-chat-msg-assistant p:last-child { margin-bottom: 0; }
		/* Line breaks count in the written text only: between the tags of a
		   table or dashboard they would show as empty lines. */
		.noviz-ai-chat-msg-assistant { white-space: normal; }
		.noviz-ai-chat-msg-assistant > p { white-space: pre-line; }
		/* The form's own button, over the plain look of the other buttons of an answer. */
		.noviz-ai-chat-msg-assistant button.erp-agent-next-step.nz-form-save:not(.erp-agent-row-id-link) { background: #1f7a5c; border-color: #1f7a5c; color: #fff; }
		.noviz-ai-chat-msg-assistant button.erp-agent-next-step.nz-form-save:not(.erp-agent-row-id-link):hover { background: #18634a; }
		.noviz-ai-free { max-width: 420px; display: flex; flex-direction: column; gap: 10px; white-space: normal; }
		.noviz-ai-free p { margin: 0; }
		.noviz-ai-free-title { font-size: 16px; font-weight: 600; }
		.noviz-ai-free label { display: flex; flex-direction: column; gap: 4px; margin: 0; font-size: 12px; font-weight: 600; color: var(--text-muted, #5b6670); }
		.noviz-ai-free .noviz-ai-free-terms { font-size: 12px; color: var(--text-muted, #5b6670); }
		.noviz-ai-free .noviz-ai-free-error { font-size: 13px; color: var(--red-600, #a4262c); }
		.noviz-ai-free-actions { display: flex; align-items: center; gap: 16px; }

		/* Staged "thinking" indicator. The whole turn (relay reasoning +
		   ERPNext fetches) runs server-side in one request, so we can't
		   stream real phase labels — the placeholder cycles through the
		   stages a turn genuinely goes through, until the real reply
		   replaces it. */
		.noviz-ai-thinking { display: inline-flex; align-items: center; gap: 8px; color: var(--text-muted, #8d99a6); }
		.noviz-ai-thinking-dot {
			width: 6px; height: 6px; border-radius: 50%; background: #4FBB9C; flex-shrink: 0;
			animation: noviz-ai-pulse 1s ease-in-out infinite;
		}
		.noviz-ai-thinking-label { transition: opacity 0.2s ease; }
		@keyframes noviz-ai-pulse { 0%, 100% { opacity: 0.25; } 50% { opacity: 1; } }

		/* Matches the class names rendererRegistry's own tableRenderer.ts/
		   cardsRenderer.ts emit — this page has no access to Pro's own
		   bundled CSS, so the same visual language is redefined here,
		   scoped to just this page. */
		.noviz-ai-chat-msg-assistant .erp-agent-report { margin-top: 10px; }
		.noviz-ai-chat-msg-assistant .erp-agent-table-scroll { overflow-x: auto; }
		.noviz-ai-chat-msg-assistant .erp-agent-table { border-collapse: collapse; width: 100%; font-size: 13px; }
		.noviz-ai-chat-msg-assistant .erp-agent-table th,
		.noviz-ai-chat-msg-assistant .erp-agent-table td { border: 1px solid var(--border-color, #d1d8dd); padding: 6px 10px; text-align: left; white-space: nowrap; }
		.noviz-ai-chat-msg-assistant .erp-agent-table th { background: var(--control-bg, #f4f5f6); font-weight: 600; }
		.noviz-ai-chat-msg-assistant .erp-agent-row-highlight { background: #fff8e1; }
		.noviz-ai-chat-msg-assistant .erp-agent-row-id-link {
			background: none; border: none; padding: 0; color: #1e7a5c; text-decoration: underline;
			cursor: pointer; font-size: inherit; font-weight: 600;
		}
		.noviz-ai-chat-msg-assistant .erp-agent-empty { color: var(--text-muted, #8d99a6); font-style: italic; }
		/* Real bug found live 2026-08-18: this styled ".erp-agent-cards"
		   (plural) — a class cardsRenderer.ts never actually emits. The
		   real single-record detail view is ".erp-agent-card" (singular,
		   one per record) containing ".erp-agent-card-row"/"-label"/
		   "-value" — those went completely unstyled (plain stacked divs,
		   no border/spacing), which is genuinely what "so many cards, so
		   many icons" was describing: not a structure problem (the HTML
		   is the SAME cardsRenderer.ts Pro's own chat renders), a missing-
		   CSS one. Ported directly from Pro's own styles.css so a single
		   quotation/customer/etc. record looks exactly like it does there. */
		.noviz-ai-chat-msg-assistant .erp-agent-card {
			border: 1px solid var(--border-color, #d1d8dd); border-radius: 12px;
			background: var(--fg-color, #fff); box-shadow: 0 1px 3px rgba(0,0,0,0.04); overflow: hidden;
		}
		.noviz-ai-chat-msg-assistant .erp-agent-card + .erp-agent-card { margin-top: 10px; }
		.noviz-ai-chat-msg-assistant .erp-agent-card-row {
			display: flex; gap: 16px; padding: 9px 14px; border-top: 1px solid var(--border-color, #d1d8dd);
		}
		.noviz-ai-chat-msg-assistant .erp-agent-card-row:first-child { border-top: none; }
		.noviz-ai-chat-msg-assistant .erp-agent-card-label {
			flex: 0 0 160px; color: var(--text-muted, #8d99a6); font-weight: 600; font-size: 11.5px;
			letter-spacing: 0.02em; text-transform: uppercase; padding-top: 1px;
		}
		.noviz-ai-chat-msg-assistant .erp-agent-card-value { flex: 1; font-size: 13px; word-break: break-word; }
		.noviz-ai-chat-msg-assistant .erp-agent-next-steps { margin-top: 10px; display: flex; gap: 8px; flex-wrap: wrap; }
		.noviz-ai-chat-msg-assistant button.erp-agent-next-step:not(.erp-agent-row-id-link) {
			background: var(--control-bg, #f4f5f6); border: 1px solid var(--border-color, #d1d8dd);
			border-radius: 6px; padding: 5px 10px; font-size: 12px; cursor: pointer;
		}
		/* Per-message export — placed right below the table/card itself,
		   matching Pro's own "Export to PDF" placement under each result,
		   not just a single page-level button. Buttons sit side-by-side
		   (not stacked full-width), matching Pro's own layout when both a
		   print export AND a real document download are available for the
		   same reply. */
		.noviz-ai-msg-export {
			margin-top: 10px; margin-right: 8px; background: none; border: 1px solid var(--border-color, #d1d8dd);
			border-radius: 6px; padding: 5px 10px; font-size: 12px; cursor: pointer; color: #1e7a5c;
			display: inline-block; text-decoration: none;
		}
		/* The REAL ERPNext-generated PDF (frappe.utils.print_format.
		   download_pdf) — filled/primary so it reads as the "real
		   document" action, distinct from the plain browser-print export
		   next to it. */
		/* The print card: a document's format and letter head, or a report's
		   orientation, with its Download PDF, below the answer's suggestions. */
		.noviz-ai-print {
			display: block; max-width: 440px; margin: 12px 0 4px; padding: 10px 12px 12px;
			border: 1px solid var(--border-color, #d1d8dd); border-left: 3px solid #1e7a5c; border-radius: 8px;
			background: var(--subtle-fg, #f7f9f8);
		}
		.noviz-ai-print-title { font-size: 11px; font-weight: 600; color: #1e7a5c; text-transform: uppercase; letter-spacing: .03em; margin-bottom: 6px; }
		.noviz-ai-print-row { display: flex; align-items: center; gap: 10px; margin: 6px 0 0; font-size: 12px; font-weight: normal; }
		.noviz-ai-print-row span { width: 84px; flex: none; color: var(--text-muted, #6c7680); }
		.noviz-ai-print-select { position: relative; flex: 1; min-width: 0; }
		.noviz-ai-print-select select { width: 100%; padding-right: 26px; cursor: pointer; }
		.noviz-ai-print-caret { position: absolute; right: 8px; top: 50%; transform: translateY(-50%); pointer-events: none; display: flex; }
		.noviz-ai-print-actions { display: flex; justify-content: flex-end; margin-top: 10px; }
		.noviz-ai-print-actions a { margin: 0; }
		.noviz-ai-doc-download {
			background: #1e7a5c; border-color: #1e7a5c; color: #fff; font-weight: 600;
		}


		/* Composer: one rounded bar, + menu, round send (ChatGPT style, the same
		   design as the other Noviz AI apps' shared noviz-chat.css). */
		.noviz-ai-chat-input-row {
			position: relative; display: flex; align-items: flex-end; gap: 6px; margin-top: 12px;
			padding: 6px 6px 6px 8px; border: 1px solid var(--border-color, #d1d8dd); border-radius: 24px;
			background: var(--card-bg, #fff); transition: border-color 0.15s ease, box-shadow 0.15s ease;
		}
		.noviz-ai-chat-input-row:focus-within { border-color: #1e7a5c; box-shadow: 0 0 0 3px rgba(30, 122, 92, 0.12); }
		.noviz-ai-chat-input {
			flex: 1; min-width: 0; resize: none; min-height: 36px; max-height: 160px; border: none; background: transparent;
			padding: 8px 4px; font: inherit; line-height: 1.4; color: var(--text-color, #1f272e);
		}
		.noviz-ai-chat-input:focus { outline: none; box-shadow: none; }
		.noviz-ai-plus, .noviz-ai-chat-send {
			flex-shrink: 0; width: 36px; height: 36px; border: none; border-radius: 50%; padding: 0;
			display: inline-flex; align-items: center; justify-content: center; cursor: pointer; font: inherit;
		}
		.noviz-ai-plus { background: transparent; color: var(--text-color, #1f272e); font-size: 24px; line-height: 1; }
		.noviz-ai-plus:hover, .noviz-ai-plus[aria-expanded="true"] { background: #e8f4ef; }
		.noviz-ai-chat-send { background: #1e7a5c; color: #fff; font-size: 18px; font-weight: 700; }
		.noviz-ai-chat-send:hover { background: #17644b; }
		.noviz-ai-plus:disabled, .noviz-ai-chat-send:disabled { opacity: 0.5; cursor: default; }
		.noviz-ai-menu {
			position: absolute; bottom: calc(100% + 8px); left: 0; z-index: 20; min-width: 220px; padding: 6px;
			background: var(--card-bg, #fff); border: 1px solid var(--border-color, #d1d8dd); border-radius: 14px;
			box-shadow: 0 8px 24px rgba(16, 24, 40, 0.12);
		}
		.noviz-ai-menu[hidden] { display: none; }
		.noviz-ai-menu-item {
			display: flex; align-items: center; gap: 10px; width: 100%; min-height: 44px; padding: 0 12px;
			border: none; border-radius: 10px; background: none; font: inherit; color: var(--text-color, #1f272e);
			text-align: left; cursor: pointer;
		}
		.noviz-ai-menu-item:hover, .noviz-ai-menu-item:focus-visible { background: #e8f4ef; outline: none; }
		.noviz-ai-menu-icon { width: 22px; text-align: center; }
		@media (max-width: 640px) {
			.noviz-ai-plus, .noviz-ai-chat-send { width: 44px; height: 44px; }
			.noviz-ai-menu { right: 0; min-width: 0; }
		}
			.noviz-ai-camera-overlay {
				position: fixed; inset: 0; background: rgba(0,0,0,0.85); z-index: 2000;
				display: flex; flex-direction: column; align-items: center; justify-content: center; gap: 14px;
			}
			.noviz-ai-camera-overlay video { max-width: 92vw; max-height: 70vh; border-radius: 8px; }
			.noviz-ai-camera-overlay .noviz-ai-camera-actions { display: flex; gap: 12px; }
			.noviz-ai-scan-note-row { display: flex; gap: 8px; padding: 10px 0 0; }
			.noviz-ai-scan-note-row input { flex: 1; }

		@media print {
			body * { visibility: hidden; }
			/* Printing one message marks it with .noviz-ai-print-this (its
			   own per-message Export PDF button, see printOnly()'s own doc
			   comment) — only the marked element and its children become
			   visible. */
			.noviz-ai-print-this, .noviz-ai-print-this * { visibility: visible; }
			.noviz-ai-print-this { position: absolute; top: 0; left: 0; width: 100%; height: auto; }
			.noviz-ai-msg-export { display: none; }
		}
	</style>`).appendTo('head');
}

class NovizAIChat {
	constructor(page) {
		this.page = page;
		this.sending = false;
		// Real conversation memory (matching Pro's own per-session chat
		// memory) — the relay's own "turnId" from the last final reply,
		// sent back as "previous_turn_id" on the NEXT message so the
		// relay can load that conversation's history and continue it
		// instead of starting fresh every message. Scoped to this page
		// instance only — a reload is a genuinely new conversation, same
		// session boundary Pro's own memory uses.
		this.lastTurnId = null;
		// The one company this chat works in (the header's selection): sent
		// with every request, so every answer is for that company. Null
		// until loaded: the server then uses the user's default company.
		this.company = null;
		this.render();
		this._listenForReports();
	}

	render() {
		this.$container = $(`
			<div class="noviz-ai-main">
				<div class="noviz-ai-header">
					<span class="noviz-ai-logo">${frappe.utils.icon('bot', 'lg')}</span>
					<div class="noviz-ai-header-text">
						<h3>${__('Noviz AI')}</h3>
						<div class="noviz-ai-subtitle">${__('ERP Assistant for')} <span class="noviz-ai-company"></span></div>
					</div>
					<button type="button" class="btn btn-default btn-sm noviz-ai-support-toggle">${__('Support')}</button>
				</div>
				<div class="noviz-ai-view noviz-ai-support" hidden></div>
				<div class="noviz-ai-view noviz-ai-chat-view">
				<div class="noviz-ai-chat-log"></div>
				<div class="noviz-ai-chat-input-row">
					<div class="noviz-ai-menu" role="menu" hidden>
						<button type="button" class="noviz-ai-menu-item noviz-ai-attach-btn" role="menuitem"><span class="noviz-ai-menu-icon">📎</span><span>${__('Attach a document')}</span></button>
						<button type="button" class="noviz-ai-menu-item noviz-ai-camera-btn" role="menuitem"><span class="noviz-ai-menu-icon">📷</span><span>${__('Scan with camera')}</span></button>
					</div>
					<button type="button" class="noviz-ai-plus" title="${__('More')}" aria-label="${__('More')}" aria-haspopup="menu" aria-expanded="false">+</button>
					<input type="file" class="noviz-ai-file-input" accept="image/jpeg,image/png,image/webp,application/pdf,.xlsx,.xlsm,.xls,.csv,.tsv" style="display:none" />
					<textarea rows="1" class="noviz-ai-chat-input"
						placeholder="${__('Ask about your ERPNext data...')}"></textarea>
					<button type="button" class="noviz-ai-chat-send" title="${__('Send')}" aria-label="${__('Send')}">↑</button>
				</div>
				</div>
			</div>
		`).appendTo(this.page.body);
		// The chat reaches to the bottom of the window, whatever stands above
		// it: a navbar in version 15, nothing in version 16.
		const fit = () => {
			const main = this.$container[0];
			if (main.offsetParent) main.style.height = `${Math.max(360, window.innerHeight - main.getBoundingClientRect().top - window.scrollY - 16)}px`;
		};
		fit();
		$(window).on('resize', fit);
		$(this.page.wrapper).closest('.page-container').on('show', fit);

		// Support: the header button switches between the chat and the Support view.
		this.support = new NovizAISupport(this.$container.find('.noviz-ai-support'));
		const $toggle = this.$container.find('.noviz-ai-support-toggle');
		$toggle.on('click', () => {
			const toSupport = this.$container.find('.noviz-ai-support').prop('hidden');
			this.$container.find('.noviz-ai-support').prop('hidden', !toSupport);
			this.$container.find('.noviz-ai-chat-view').prop('hidden', toSupport);
			$toggle.text(toSupport ? __('Chat') : __('Support'));
			if (toSupport) this.support.show();
		});

		this.loadCompanies();
		this.$log = this.$container.find('.noviz-ai-chat-log');
		this.$input = this.$container.find('.noviz-ai-chat-input');
		this.$sendBtn = this.$container.find('.noviz-ai-chat-send');
		this.$fileInput = this.$container.find('.noviz-ai-file-input');

		this.$sendBtn.on('click', () => this.send());
		// Real port of Pro's own Composer.tsx attach/camera pair. Size caps
		// match what the relay's own scan route enforces server-side via
		// multer: an image (jpeg|png|webp) at 2MB, a PDF at 5MB (a real
		// customer PO usually arrives as a PDF, added 2026-09-02).
		const MAX_IMAGE_BYTES = 2 * 1024 * 1024;
		const MAX_PDF_BYTES = 5 * 1024 * 1024;
		this.$container.find('.noviz-ai-attach-btn').on('click', () => {
			if (!this.sending) this.$fileInput.trigger('click');
		});
		this.$fileInput.on('change', (e) => {
			const file = e.target.files && e.target.files[0];
			e.target.value = '';
			if (!file) return;
			const isPdf = file.type === 'application/pdf' || /\.pdf$/i.test(file.name || '');
			const isTable = this._isTable(file);
			if (file.size > (isPdf || isTable ? MAX_PDF_BYTES : MAX_IMAGE_BYTES)) {
				frappe.msgprint(isPdf || isTable
					? __('That file is too large — please pick one under 5MB.')
					: __('That image is too large — please pick one under 2MB.'));
				return;
			}
			this.promptForNoteAndSend(file);
		});
		this.$container.find('.noviz-ai-camera-btn').on('click', () => {
			if (!this.sending) this.openCamera();
		});
		this.$input.on('keydown', (e) => {
			if (e.key === 'Enter' && !e.shiftKey) {
				e.preventDefault();
				if (!this.sending) this.send();
			}
		});
		// One line to start; grows with the text up to the CSS max-height.
		this.$input.on('input', () => this._fitInput());

		// The + menu (ChatGPT style): Attach and Scan, then the items the relay
		// says this site's ERP supports; an item it cannot answer shows its
		// empty answer ("No emails.") without a request.
		this.$menu = this.$container.find('.noviz-ai-menu');
		this.$plus = this.$container.find('.noviz-ai-plus');
		const closeMenu = () => {
			this.$menu.prop('hidden', true);
			this.$plus.attr('aria-expanded', 'false');
		};
		this.$plus.on('click', () => {
			if (this.$menu.prop('hidden')) {
				if (this.sending) return;
				this.$menu.prop('hidden', false);
				this.$plus.attr('aria-expanded', 'true');
			} else {
				closeMenu();
			}
		});
		this.$menu.on('click', '.noviz-ai-menu-item', closeMenu);
		$(document).on('click.noviz-ai-menu', (e) => {
			if (!this.$menu.prop('hidden') && !$(e.target).closest('.noviz-ai-chat-input-row').length) closeMenu();
		});
		$(document).on('keydown.noviz-ai-menu', (e) => { if (e.key === 'Escape') closeMenu(); });
		const MENU_ICONS = { my_work: '📋', approvals: '⏳', mail: '✉️', notifications: '🔔' };
		frappe.call({ method: 'noviz_ai.api.chat_menu', callback: (r) => {
			(r.message || []).forEach((item) => {
				const $item = $('<button type="button" class="noviz-ai-menu-item" role="menuitem"></button>')
					.append($('<span class="noviz-ai-menu-icon"></span>').text(MENU_ICONS[item.id] || '•'))
					.append($('<span></span>').text(item.label));
				$item.on('click', () => {
					if (this.sending) return;
					// An item the relay answers without the model (My work) carries its query.
					if (item.query) {
						this.addMessage('user', item.label);
						return this.runQuery(item.query);
					}
					if (item.prompt) return this.send(item.prompt);
					this.addMessage('user', item.label);
					this.addMessage('assistant', item.empty || '');
				});
				this.$menu.append($item);
			});
		} });

		// Real, explicit product ask (2026-08-22): "u generate next page
		// urself too... now it needs to send llm, remove that" — a
		// "Show me more"/"Download complete PDF" button carries a
		// data-query payload ({tool, args}) whenever the relay already
		// knows the exact next call with zero reasoning required
		// (relayReasoningEngine.ts's own NextStep.query). Bound BEFORE
		// the data-action handler below and stops it from also firing on
		// the SAME click (jQuery runs every matching delegated handler in
		// registration order otherwise — this button matches both
		// selectors on purpose, data-action stays as a fallback attribute
		// for an older plugin build, never meant to double-fire here) —
		// calls noviz_ai.api.next_page directly instead of send_message,
		// skipping the LLM (and its own real system-prompt-plus-tools
		// token cost) entirely for this click.
		this.$log.on('click', '.erp-agent-next-page[data-query]', (e) => {
			e.stopImmediatePropagation();
			if (this.sending) return;
			const $btn = $(e.currentTarget);
			let payload;
			try {
				payload = JSON.parse($btn.attr('data-query'));
			} catch (err) {
				// Malformed payload should never happen (server-generated),
				// but never silently do nothing on a real click — fall back
				// to the normal LLM-driven path via data-action instead.
				return this.send($btn.attr('data-action'), true);
			}
			// A button of a form (the relay's forms): its values go with the click.
			const form = $btn.closest('form.nz-form')[0];
			if (form) payload = { ...payload, args: { ...(payload.args || {}), values: noviz_ai_form_values(form) } };
			this.runQuery(payload);
		});
		// A form's link field (data-link, or data-link-from: the field that names the record type) offers ERPNext's own search, as this user.
		this.$log.on('input focusin', '.nz-form input[data-link], .nz-form input[data-link-from]', (e) => noviz_ai_link_search(e.currentTarget));
		// A row's own id, or a next_steps action button, inside the
		// injected HTML is a real clickable prompt-sender — same
		// data-action -> click delegation ResponseView.tsx wires for
		// Pro's own chat. Delegated on the log itself since these
		// buttons come from server-rendered HTML injected after the
		// fact, not elements this file created directly.
		// A server-injected pagination step (relayReasoningEngine.ts's own
		// NextStep, hidden:true) carries a precise instruction the person
		// never asked to see typed into their own chat history —
		// data-hidden="1" tells send() to skip the visible user bubble for
		// this one click while still making the real request.
		this.$log.on('click', '.erp-agent-next-step[data-action]', (e) => {
			if (this.sending) return;
			const $btn = $(e.currentTarget);
			this.send($btn.attr('data-action'), $btn.attr('data-hidden') === '1');
		});
		// Per-message export button, appended in addMessage() below —
		// delegated the same way since it's added to server-rendered
		// content after the fact. Bound to ".noviz-ai-print-export"
		// specifically, NOT the shared ".noviz-ai-msg-export" visual
		// class — real bug found live: the Download PDF link (real
		// ERPNext PDF, appendDocumentLink below) also carries
		// ".noviz-ai-msg-export" purely for matching button styling,
		// so binding this handler to that class made clicking Download
		// PDF ALSO trigger window.print() on top of its own real
		// navigation — the user saw "print the details" instead of the
		// actual document PDF.
		this.$log.on('click', '.noviz-ai-print-export', (e) => {
			this.printOnly($(e.currentTarget).closest('.noviz-ai-chat-msg'));
		});

		this.addMessage(
			'assistant',
			__('Hi! Ask me anything about your ERPNext data — quotations, sales orders, or customers.')
		);

		// Real first-time-setup screen — before this existed, an
		// unconfigured site rendered this exact chat box anyway, and the
		// FIRST sign anything was wrong was a raw error dialog the moment
		// someone actually typed a question. Checked async so the chat
		// shell itself still renders instantly either way.
		this.checkStatus();
		// Company Policy is a server-side, per-tenant concept (Noviz AI
		// Settings' own module_policies table, synced to the relay via
		// sync_module_policies() and enforced there against every turn)
		// — it never needed a second display surface inside the chat
		// window itself. An admin who wants to see/edit it already has
		// Noviz AI Settings for that. (Previously showed a collapsible
		// panel here via loadCompanyPolicy() — removed.)
	}

	/** noviz_ai.api.get_status() is safe to call even when nothing is
	 *  configured at all (unlike send_message, which throws on purpose
	 *  once an actual chat attempt is made) — real pre-flight state, not
	 *  a guess from whether the page loaded. */
	checkStatus() {
		frappe.call({
			method: 'noviz_ai.api.get_status',
			callback: (r) => {
				const status = r.message || {};
				if (status.configured) return;

				this.$input.prop('disabled', true);
				this.$sendBtn.prop('disabled', true);
				this.$input.attr('placeholder', __('Noviz AI is not set up yet'));

				const $setup = $('<div class="noviz-ai-chat-msg noviz-ai-chat-msg-assistant noviz-ai-setup-notice"></div>').appendTo(this.$log);
				if (status.free_month) {
					this.freeMonthForm($setup, status.free_month);
				} else {
					$setup.text(__('Noviz AI is not set up yet. Ask your ERPNext administrator to open this page and start the free month, or to enter a key in Noviz AI Settings.'));
				}
			},
		});
	}

	/** The free month, asked for here by an administrator while the site has no
	 *  key yet (noviz_ai/free_month.py): company and e-mail, one button, and the
	 *  chat is ready. A site that already has a key from noviz.in enters it in
	 *  Noviz AI Settings. */
	freeMonthForm($box, details) {
		const link = (href, text) => `<a href="${href}" target="_blank" rel="noopener">${text}</a>`;
		$box.html(`<form class="noviz-ai-free" novalidate>
			<div class="noviz-ai-free-title">${__('Start your free month')}</div>
			<p>${__('Start your free month of Noviz AI for this ERPNext site. Your access key is created and saved automatically.')}</p>
			<label>${__('Company')}<input class="form-control" name="company" type="text" maxlength="100" autocomplete="organization"></label>
			<label>${__('Business e-mail')}<input class="form-control" name="email" type="email" maxlength="200" autocomplete="email"></label>
			<p class="noviz-ai-free-terms">${__('By starting you accept the {0} and the {1}. Company, e-mail and site address are sent to Noviz AI.', [
				link('https://noviz.in/terms.html', __('terms')), link('https://noviz.in/privacy.html', __('privacy policy')),
			])}</p>
			<p class="noviz-ai-free-error" role="alert" hidden></p>
			<div class="noviz-ai-free-actions"><button type="submit" class="btn btn-primary btn-sm">${__('Start free month')}</button>
			<a href="/app/noviz-ai-settings">${__('I have a key')}</a></div>
		</form>`);
		const $form = $box.find('form');
		const $company = $form.find('[name=company]').val(details.company || '');
		const $email = $form.find('[name=email]').val(details.email || '');
		const $button = $form.find('button');
		const say = (text) => $form.find('.noviz-ai-free-error').text(text).prop('hidden', !text);
		$form.on('input', () => say(''));
		$form.on('submit', (e) => {
			e.preventDefault();
			if ($button.prop('disabled')) return;
			const company = $company.val().trim();
			const email = $email.val().trim();
			if (!company) return say(__('Enter your company name.')), $company.focus();
			if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) return say(__('Enter a valid e-mail address.')), $email.focus();
			say('');
			const busy = (on) => {
				$form.find('input, button').prop('disabled', on);
				$button.text(on ? __('Creating your access…') : __('Start free month'));
			};
			busy(true);
			frappe.call({
				method: 'noviz_ai.free_month.start',
				args: { company, email, site_url: window.location.origin },
				silent: true,
				callback: (r) => {
					$box.remove();
					this.$input.prop('disabled', false).attr('placeholder', __('Ask about your ERPNext data...'));
					this.$sendBtn.prop('disabled', false);
					this.addMessage('assistant', __('Your free month is active until {0}. Ask your first question.', [frappe.datetime.str_to_user(r.message.free_until)]));
					this.$input.focus();
				},
				error: (r) => {
					busy(false);
					let text = '';
					try {
						text = JSON.parse(JSON.parse(r._server_messages)[0]).message;
					} catch (err) {
						text = '';
					}
					say($('<div>').html(frappe.dom.remove_script_and_style(text)).text() || __('The free month could not be started. Please try again shortly.'));
				},
			});
		});
	}

	/** Prints ONLY the given element (one message, via its own per-message
	 *  Export PDF button) — the browser's own native print-to-PDF, no
	 *  jsPDF/html2canvas dependency added to this thin plugin. The marker
	 *  class is removed on the browser's own 'afterprint' event (fires
	 *  whether the user actually printed or cancelled the dialog), so
	 *  the page returns to normal either way without a fixed timeout
	 *  guess. */
	printOnly($el) {
		$el.addClass('noviz-ai-print-this');
		const cleanup = () => {
			$el.removeClass('noviz-ai-print-this');
			window.removeEventListener('afterprint', cleanup);
		};
		window.addEventListener('afterprint', cleanup);
		window.print();
	}

	/** Real ERPNext-generated PDF for the one record this reply is about
	 *  (relayReasoningEngine.ts's own "document" field on a single-record
	 *  ".get" reply) — the SAME frappe.utils.print_format.download_pdf
	 *  endpoint ERPNext's own "Print"/"Download PDF" desk button calls.
	 *  Built and opened entirely client-side: unlike Pro's chat (a
	 *  separate origin, has to proxy the PDF bytes through its own
	 *  backend), this page IS a page inside the customer's own real
	 *  Frappe site, so the browser's already-authenticated session cookie
	 *  carries straight through — no relay round-trip, no new backend
	 *  route, and the real per-user/per-document ERPNext permission check
	 *  applies exactly as if they'd clicked ERPNext's own button. */
	appendDocumentLink($msg, doc) {
		const url = `/api/method/frappe.utils.print_format.download_pdf?doctype=${encodeURIComponent(doc.doctype)}&name=${encodeURIComponent(doc.id)}&no_letterhead=0`;
		$(`<a href="${url}" target="_blank" rel="noopener" class="noviz-ai-msg-export noviz-ai-doc-download">${__('Download PDF')}</a>`).appendTo($msg);
	}

	/** report.generate's real download link — see relayReasoningEngine.ts's
	 *  own buildReportSpec doc comment for the full architecture. Real
	 *  bug found live 2026-08-20, fixed twice over on the way here:
	 *  (1) the model's own prose reply already contains a markdown
	 *  [text](url) link, but frappe.markdown() (this page's own real
	 *  renderer) does not reliably linkify it — confirmed live, inert
	 *  plain text, no working href. Fixed by building a real, separate
	 *  anchor element instead (same reasoning appendDocumentLink above
	 *  already uses).
	 *  (2) an earlier version of this feature had the relay itself fetch
	 *  rows and render/host the PDF — this conflicted with the core
	 *  architectural principle of never moving bulk row data through the
	 *  relay/LLM. Now `report.spec` is a small description (never a row
	 *  of data) — this builds a link straight to api.py's own
	 *  generate_report_pdf, which fetches the real rows and renders the
	 *  PDF entirely on ITS OWN, directly against ERPNext (zero network
	 *  hop, same box) — the relay never sees a row or a PDF byte. */
	appendReportLink($msg, report) {
		const label = report.title ? __('Download {0}', [report.title]) : __('Download Report');
		const url = `/api/method/noviz_ai.api.generate_report_pdf?spec=${encodeURIComponent(JSON.stringify(report.spec))}`;
		$(`<a href="${url}" target="_blank" rel="noopener" class="noviz-ai-msg-export noviz-ai-doc-download">${label}</a>`).appendTo($msg);
	}

	/** `html` (when present) is real, pre-rendered markup from the relay
	 *  (rendererRegistry) — injected as-is, appended after the markdown-
	 *  rendered text reply, same "text explains, table shows the real
	 *  rows" layout Pro's own chat uses. A per-message Export PDF button
	 *  is added right below it, matching Pro's own placement. */
	/** Turn the given assistant bubble into a staged, animated "thinking"
	 *  indicator and return a stop() to call the moment the real reply
	 *  arrives (or the request errors). The turn itself is one blocking
	 *  server request — these stages are the phases a turn really passes
	 *  through, shown on a timer so the wait doesn't feel dead, not live
	 *  progress from the server. */
	_startThinking($bubble) {
		const stages = [
			__('Thinking…'),
			__('Fetching your ERPNext data…'),
			__('Reasoning over the results…'),
			__('Checking the numbers…'),
			__('Putting your answer together…'),
		];
		$bubble.empty().append(
			$('<span class="noviz-ai-thinking"></span>')
				.append('<span class="noviz-ai-thinking-dot"></span>')
				.append($('<span class="noviz-ai-thinking-label"></span>').text(stages[0]))
		);
		let i = 0;
		const $label = $bubble.find('.noviz-ai-thinking-label');
		const timer = setInterval(() => {
			if (!$label.closest('body').length) { clearInterval(timer); return; }
			i = (i + 1) % stages.length;
			$label.css('opacity', 0);
			setTimeout(() => $label.text(stages[i]).css('opacity', 1), 200);
		}, 2600);
		return () => clearInterval(timer);
	}

	// A call the relay answers without the model ({tool, args}): a button's
	// data-query, or a menu item's query. Same fetch loop as a question.
	runQuery(payload) {
		this.sending = true;
		this.$sendBtn.prop('disabled', true);
		const $placeholder = this.addMessage('assistant', __('Loading...'));
		const stopThinking = this._startThinking($placeholder);
		// Many records are changed a few seconds at a time: Stop ends after the part that is running, and the
		// same click sent again says what was done and offers the rest (nothing runs twice).
		const run = { stop: false };
		if (payload.tool === 'changes.run') {
			$(`<button type="button" class="btn btn-xs btn-default noviz-ai-stop" style="margin-left:8px">${__('Stop')}</button>`)
				.on('click', (e) => { run.stop = true; $(e.currentTarget).prop('disabled', true).text(__('Stopping...')); })
				.appendTo($placeholder);
		}
		return this._call('noviz_ai.api.next_page', { tool: payload.tool, args: JSON.stringify(payload.args || {}), can_continue: 1, can_wait: 1, company: this.company })
			.then((message) => this._untilFinal(message, run))
			.then((message) => (message && message.stopped ? this._call('noviz_ai.api.next_page', { tool: payload.tool, args: JSON.stringify({ turnId: payload.args.turnId, token: payload.args.token }), can_continue: 1, company: this.company }).then((next) => this._untilFinal(next)) : message))
			.then(
				(message) => { stopThinking(); this._renderTurnResult($placeholder, message); },
				() => { stopThinking(); $placeholder.remove(); }
			)
			.finally(() => {
				stopThinking();
				this.sending = false;
				this.$sendBtn.prop('disabled', false);
			});
	}

	addMessage(role, text, html) {
		const cssClass = role === 'user' ? 'noviz-ai-chat-msg-user' : 'noviz-ai-chat-msg-assistant';
		const $msg = $(`<div class="noviz-ai-chat-msg ${cssClass}"></div>`).appendTo(this.$log);
		if (role === 'assistant') {
			// The model's own prose is still markdown (bold labels, bullet
			// lists) even when a real table also follows it — rendered via
			// Frappe's own built-in sanitizing renderer, not a new
			// dependency. User's own input stays plain text — no reason to
			// interpret what THEY typed as markup.
			$msg.html(frappe.markdown(text));
			if (html) {
				$msg.append(html);
				$(`<button type="button" class="noviz-ai-msg-export noviz-ai-print-export">${__('Export PDF')}</button>`).appendTo($msg);
				this.addPrintChoices($msg);
			}
		} else {
			$msg.text(text);
		}
		this.$log.scrollTop(this.$log[0].scrollHeight);
		return $msg;
	}

	/** The print choice before a Download PDF, as ERPNext's own print dialogs
	 *  offer it, in one card under the answer: a document's print formats
	 *  (ERPNext's list and order, the user's last one preselected, else the
	 *  DocType's default) and letter heads when the site has them; an ERPNext
	 *  report's orientation. Nothing to choose: the plain button, as before. */
	addPrintChoices($root) {
		$root.find('a[href*="frappe.utils.print_format.download_pdf"]').each((_, a) => {
			const $link = $(a);
			if ($link.closest('.noviz-ai-print').length) return;
			const doctype = new URL($link.attr('href'), window.location.origin).searchParams.get('doctype');
			if (!doctype) return;
			frappe.model.with_doctype(doctype, () => {
				const formats = frappe.meta.get_print_formats(doctype) || [];
				const byDefault = frappe.get_meta(doctype).default_print_format || 'Standard';
				const last = (frappe.model.user_settings[doctype] || {}).noviz_print_format;
				const selected = formats.includes(last) ? last : formats.includes(byDefault) ? byDefault : formats[0];
				const letterheads = Object.keys(frappe.boot.letter_heads || {});
				if (formats.length <= 1 && !letterheads.length) return;
				const rows = [];
				if (formats.length > 1) {
					rows.push({ name: 'format', label: __('Format'), items: formats.map((f) => [f, f === byDefault ? `${f} (${__('default')})` : f]), selected });
				}
				if (letterheads.length) {
					rows.push({ name: 'letterhead', label: __('Letter Head'), items: [['', __("Document's letter head")], ...letterheads.map((l) => [l, l])], selected: '' });
				}
				this._printCard($link, rows, (url, v) => {
					if (v.format) url.searchParams.set('format', v.format);
					if (v.letterhead) url.searchParams.set('letterhead', v.letterhead);
					else url.searchParams.delete('letterhead');
				});
				// The format downloaded is kept as the user's last one for this DocType.
				$link.on('click', () => {
					const chosen = new URL($link.attr('href'), window.location.origin).searchParams.get('format');
					if (chosen) frappe.model.user_settings.save(doctype, 'noviz_print_format', chosen);
				});
			});
		});
		$root.find('a[href*="noviz_ai.api.generate_report_pdf"]').each((_, a) => {
			const $link = $(a);
			if ($link.closest('.noviz-ai-print').length) return;
			let spec;
			try {
				spec = JSON.parse(new URL($link.attr('href'), window.location.origin).searchParams.get('spec') || '');
			} catch (e) {
				return;
			}
			// The same rows as Excel, to work on and send back. Its link follows the choices made for the PDF.
			if (spec && !$link.data('excel')) {
				$link.data('excel', 1);
				$('<a target="_blank" rel="noopener"></a>').addClass($link.attr('class') || '').text(__('Download Excel'))
					.on('click', (e) => $(e.currentTarget).attr('href', $link.attr('href').replace('generate_report_pdf', 'generate_report_excel')))
					.attr('href', $link.attr('href').replace('generate_report_pdf', 'generate_report_excel')).insertAfter($link);
			}
			// Only ERPNext's own reports; a PDF of the answer's own table keeps its plain button.
			if (!spec || spec.source !== 'named_report') return;
			const current = spec.orientation === 'Portrait' ? 'Portrait' : 'Landscape';
			this._printCard($link, [{ name: 'orientation', label: __('Orientation'), items: [['Landscape', __('Landscape')], ['Portrait', __('Portrait')]], selected: current }], (url, v) => {
				url.searchParams.set('spec', JSON.stringify({ ...spec, orientation: v.orientation }));
			});
		});
	}

	/** One card: its choices and the Download PDF button together, below the
	 *  answer's suggestion buttons; each choice is set on the link as it changes. */
	_printCard($link, rows, apply) {
		const $card = $(`<div class="noviz-ai-print"><div class="noviz-ai-print-title">${__('Print')}</div></div>`);
		const $selects = rows.map((r) => {
			const $select = $('<select class="form-control input-sm"></select>').attr('name', r.name);
			r.items.forEach(([value, text]) => $('<option></option>').attr('value', value).text(text).prop('selected', value === r.selected).appendTo($select));
			// Frappe's own select look: its select icon over the field (controls/select.js).
			const $field = $('<div class="noviz-ai-print-select"></div>').append($select, $(`<div class="noviz-ai-print-caret">${frappe.utils.icon('select', 'xs')}</div>`));
			$('<label class="noviz-ai-print-row"></label>').append($('<span></span>').text(r.label), $field).appendTo($card);
			return $select;
		});
		const update = () => {
			const url = new URL($link.attr('href'), window.location.origin);
			apply(url, Object.fromEntries($selects.map(($s) => [$s.attr('name'), $s.val()])));
			$link.attr('href', url.pathname + url.search);
		};
		$selects.forEach(($s) => $s.on('change', update));
		update();
		const $row = $link.closest('.erp-agent-next-steps');
		($row.length ? $row : $link).after($card);
		$('<div class="noviz-ai-print-actions"></div>').append($link, $link.data('excel') ? $row.find('a[href*="generate_report_excel"]') : null).appendTo($card);
	}

	/** Shared by send() and sendImage() — the actual result rendering is
	 *  identical either way (a normal chat turn or a scanned-image turn
	 *  both finish as the SAME {reply, html, document, turnId} shape),
	 *  only how the turn STARTS differs. */
	_renderTurnResult($thinking, message) {
		const reply = (message && message.reply) || __('No reply received.');
		$thinking.html(frappe.markdown(reply));
		if (message && message.html) {
			$thinking.append(message.html);
			$(`<button type="button" class="noviz-ai-msg-export noviz-ai-print-export">${__('Export PDF')}</button>`).appendTo($thinking);
		}
		if (message && message.document) {
			this.appendDocumentLink($thinking, message.document);
		}
		if (message && message.report && message.report.spec) {
			this.appendReportLink($thinking, message.report);
		}
		this.addPrintChoices($thinking);
		if (message && message.waiting) this._waitFor(message.waiting);
		// Track the relay's own turnId so the NEXT message continues this
		// same conversation instead of starting fresh — real memory, not
		// just a longer single reply. Works the same way whether the turn
		// started from typed text or a scanned image.
		if (message && message.turnId) {
			this.lastTurnId = message.turnId;
		}
		this.$log.scrollTop(this.$log[0].scrollHeight);
	}

	/** `promptOverride` lets a row-id click / next-step button send a
	 *  real new prompt without the user retyping it — same mechanism
	 *  the ordinary input box uses underneath. `hidden` (only ever true
	 *  for a server-injected pagination step's own next-step button —
	 *  see the click handler above) skips adding that literal instruction
	 *  as a visible user chat bubble; the real request and "Thinking..."
	 *  placeholder still happen exactly the same either way. */
	/** The text box's height follows its text (one line to start). */
	_fitInput() {
		const el = this.$input[0];
		if (!el) return;
		el.style.height = 'auto';
		el.style.height = `${el.scrollHeight}px`;
	}

	send(promptOverride, hidden) {
		const prompt = (promptOverride || this.$input.val()).trim();
		if (!prompt || this.sending) return;

		this.sending = true;
		this.$sendBtn.prop('disabled', true);
		if (!promptOverride) {
			this.$input.val('');
			this._fitInput();
		}
		if (!hidden) this.addMessage('user', prompt);
		const $thinking = this.addMessage('assistant', __('Thinking...'));
		const stopThinking = this._startThinking($thinking);

		this._call('noviz_ai.api.send_message', { prompt: prompt, previous_turn_id: this.lastTurnId, can_continue: 1, can_wait: 1, company: this.company })
			.then((message) => this._untilFinal(message))
			.then(
				(message) => { stopThinking(); this._renderTurnResult($thinking, message); },
				() => {
					// frappe.call already shows the real server error to the
					// user via its own dialog — just clear the placeholder
					// rather than showing a second, redundant message.
					stopThinking();
					$thinking.remove();
				}
			)
			.finally(() => {
				stopThinking();
				this.sending = false;
				this.$sendBtn.prop('disabled', false);
			});
	}

	/** The header's company: the companies this user may work in (ERPNext's
	 *  own permissions, noviz_ai.api.companies), starting on the user's
	 *  default company or the one chosen last time on this browser. One
	 *  company at a time, never all. A change starts a new conversation:
	 *  the earlier answers were for the other company. */
	loadCompanies() {
		const $slot = this.$container.find('.noviz-ai-company');
		const storageKey = `noviz_ai_company:${frappe.session.user}`;
		$slot.text(frappe.defaults.get_default('company') || frappe.sys_defaults.company || '');
		frappe.call({ method: 'noviz_ai.api.companies', callback: (r) => {
			const data = r.message || {};
			const companies = Array.isArray(data.companies) ? data.companies : [];
			let remembered = null;
			try { remembered = window.localStorage.getItem(storageKey); } catch (e) { /* storage unavailable */ }
			this.company = companies.includes(remembered) ? remembered : (data.selected || null);
			if (companies.length < 2) {
				if (this.company) $slot.text(this.company);
				return;
			}
			const $select = $('<select class="noviz-ai-company-select"></select>').attr('aria-label', __('Company'));
			companies.forEach((name) => $select.append($('<option></option>').val(name).text(name)));
			$select.val(this.company);
			$select.on('change', () => {
				this.company = $select.val();
				try { window.localStorage.setItem(storageKey, this.company); } catch (e) { /* storage unavailable */ }
				this.lastTurnId = null;
				this.addMessage('assistant', __('Now working in {0}.', [this.company]));
			});
			$slot.empty().append($select);
		} });
	}

	/** frappe.call as a promise: resolves with the method's message, rejects
	 *  on a server error (which frappe.call has already shown in its dialog). */
	_call(method, args) {
		return new Promise((resolve, reject) => {
			frappe.call({ method, args, callback: (r) => resolve(r.message), error: reject });
		});
	}

	/** A long turn runs in several short requests (api.py's
	 *  WORK_SECONDS_PER_REQUEST): while the server answers "working", ask it
	 *  to continue the same turn until the final answer arrives. */
	_untilFinal(message, run) {
		if (message && message.status === 'working' && message.turnId) {
			if (run && run.stop) return Promise.resolve({ stopped: true });
			if (message.report) return this._runReport(message.turnId).then((next) => this._untilFinal(next));
			return this._call('noviz_ai.api.continue_turn', { turn_id: message.turnId }).then((next) => this._untilFinal(next, run));
		}
		return Promise.resolve(message);
	}

	/** A report that may take long, in a request of its own. Still running
	 *  after REPORT_WAIT_MS: ERPNext prepares it in the background instead
	 *  and the question is answered at once; the first request's outcome is
	 *  then left aside (a plain fetch, so its late error opens no dialog). */
	_runReport(turnId) {
		const REPORT_WAIT_MS = 25000;
		return new Promise((resolve, reject) => {
			let moved = false;
			const timer = setTimeout(() => {
				moved = true;
				this._call('noviz_ai.api.continue_turn', { turn_id: turnId, background: 1 }).then((next) => {
					// Finished in that moment: the first request brings the answer.
					if (next && next.status === 'running') { moved = false; return; }
					resolve(next);
				}, reject);
			}, REPORT_WAIT_MS);
			fetch('/api/method/noviz_ai.api.continue_turn', {
				method: 'POST',
				headers: { 'X-Frappe-CSRF-Token': frappe.csrf_token, 'Content-Type': 'application/json', Accept: 'application/json' },
				body: JSON.stringify({ turn_id: turnId }),
			}).then(async (res) => {
				const body = await res.json().catch(() => ({}));
				if (body.message && body.message.status === 'superseded') return;
				clearTimeout(timer);
				if (res.ok) return resolve(body.message);
				if (moved) return;
				let text = body.exception || __('ERPNext could not finish this report (HTTP {0}).', [res.status]);
				try { text = JSON.parse(JSON.parse(body._server_messages)[0]).message || text; } catch (e) { /* no server message */ }
				frappe.msgprint(text);
				reject(new Error(text));
			}).catch((err) => { if (!moved) { clearTimeout(timer); reject(err); } });
		});
	}

	/** Reports ERPNext is preparing for this user's questions. Kept in the
	 *  browser, so one that is ready after the chat was closed opens when
	 *  the chat is opened again. */
	_waitingReports(change) {
		const key = `noviz_ai_waiting_reports:${frappe.session.user}`;
		const DAY = 24 * 3600 * 1000;
		let kept = {};
		try { kept = JSON.parse(window.localStorage.getItem(key)) || {}; } catch (e) { kept = this._waitingHere || {}; }
		Object.keys(kept).forEach((name) => { if (Date.now() - kept[name].at > DAY) delete kept[name]; });
		if (change) {
			change(kept);
			this._waitingHere = kept;
			try { window.localStorage.setItem(key, JSON.stringify(kept)); } catch (e) { /* storage unavailable: kept while the page is open */ }
		}
		return kept;
	}

	_waitFor(reports) {
		this._waitingReports((kept) => reports.forEach((r) => { kept[r.name] = { title: r.title, query: r.query, company: this.company, at: Date.now() }; }));
		// Ready before this answer arrived: ERPNext's message has already passed.
		this._openReadyReports();
	}

	/** ERPNext tells the user's screens itself when a report is ready
	 *  ("report_generated", what its own report page listens to). It sends
	 *  nothing when one fails, so the ones waited for are also checked now
	 *  and then, and once when the chat opens. */
	_listenForReports() {
		frappe.realtime.on('report_generated', (data) => {
			if (data && this._waitingReports()[data.name]) this._openReport(data.name);
		});
		setInterval(() => this._openReadyReports(), 60000);
		this._openReadyReports();
	}

	_openReadyReports() {
		const names = Object.keys(this._waitingReports());
		if (!names.length || !this.$log.closest('body').length) return;
		frappe.xcall('noviz_ai.api.prepared_reports_status', { names: JSON.stringify(names) }).then((status) => {
			names.filter((name) => (status || {})[name] === 'done').forEach((name) => this._openReport(name));
		}, () => { /* asked again at the next check */ });
	}

	/** The report as the agent's own message: nobody asked again. Taken off
	 *  the list first, so it opens once. The question being typed or
	 *  answered at that moment is not touched. */
	_openReport(name) {
		let report;
		this._waitingReports((kept) => { report = kept[name]; delete kept[name]; });
		if (!report) return;
		this._call('noviz_ai.api.next_page', { tool: report.query.tool, args: JSON.stringify(report.query.args), can_continue: 1, can_wait: 1, company: report.company })
			.then((message) => this._untilFinal(message))
			.then((message) => {
				const answering = this.sending ? this.$log.children('.noviz-ai-chat-msg').last() : null;
				const $msg = this.addMessage('assistant', '');
				if (answering && answering.length) $msg.insertBefore(answering);
				// The conversation goes on from the user's own last question.
				const lastTurnId = this.lastTurnId;
				this._renderTurnResult($msg, message);
				this.lastTurnId = lastTurnId;
			}, () => {
				// Noviz AI could not be reached: tried again at the next checks, three times in all.
				report.tries = (report.tries || 0) + 1;
				if (report.tries < 3) this._waitingReports((kept) => { kept[name] = report; });
			});
	}

	/** An Excel or CSV file: the relay reads its rows; nothing is changed before the user confirms. */
	_isTable(file) {
		return /\.(xlsx|xlsm|xls|csv|tsv)$/i.test((file && file.name) || '');
	}

	/** A short optional note travels alongside the image (e.g. "this is
	 *  from our supplier X") — same real field agent.routes.ts's own
	 *  /scan route has always accepted, ported here as a plain prompt
	 *  dialog rather than a persistent input, since it's genuinely
	 *  optional and per-image.
	 *
	 *  Real bug found live via browser testing: Frappe's own default
	 *  Dialog behavior closes on an outside/backdrop click OR Escape,
	 *  with NO callback and no visible feedback — an accidental
	 *  off-target click silently discarded the already-picked image,
	 *  with nothing telling the person their scan never went anywhere
	 *  (confirmed live: a coordinate slightly off the real Send button
	 *  landed on the backdrop instead and the request never fired at
	 *  all). `static: true` is Frappe's own documented option for
	 *  exactly this — the ONLY ways to close this dialog now are the
	 *  explicit Send action or its own visible × button, never an
	 *  accidental miss-click. `onhide` cleans up the dialog's own DOM
	 *  element every time it closes (either path), rather than leaving
	 *  a hidden, orphaned one behind for every scan attempted in a long
	 *  session — also confirmed live (the SAME accidental-dismiss
	 *  incident left a real second stacked dialog in the page). */
	promptForNoteAndSend(file) {
		const d = new frappe.ui.Dialog({
			title: this._isTable(file) ? __('Send table file') : __('Scan document'),
			static: true,
			fields: [
				{ fieldtype: 'Data', fieldname: 'note', label: __('Note (optional)'), description: this._isTable(file) ? __('What to do with it, e.g. update the selling prices from this list.') : __('Anything that helps, e.g. which supplier or customer this is from.') },
			],
			primary_action_label: __('Send'),
			primary_action: (values) => {
				d.hide();
				this.sendImage(file, values.note || '');
			},
			onhide: () => d.$wrapper.remove(),
		});
		d.show();
	}

	/** Real port of Pro's own CameraCapture.tsx — live camera preview,
	 *  one frame captured to canvas on demand, exported as JPEG stepping
	 *  quality down [0.85, 0.7, 0.55, 0.4] until under the same 2MB cap
	 *  the relay enforces, media stream always stopped on close (capture,
	 *  cancel, or the browser denying camera access) so the camera light
	 *  never stays on after this overlay closes. */
	openCamera() {
		const MAX_IMAGE_BYTES = 2 * 1024 * 1024;
		const $overlay = $(`
			<div class="noviz-ai-camera-overlay">
				<video autoplay playsinline></video>
				<div class="noviz-ai-camera-actions">
					<button type="button" class="btn btn-primary noviz-ai-camera-capture">${__('Capture')}</button>
					<button type="button" class="btn btn-secondary noviz-ai-camera-cancel">${__('Cancel')}</button>
				</div>
			</div>
		`).appendTo(document.body);
		const $video = $overlay.find('video')[0];
		let stream = null;

		const close = () => {
			if (stream) stream.getTracks().forEach((t) => t.stop());
			$overlay.remove();
		};
		$overlay.find('.noviz-ai-camera-cancel').on('click', close);

		navigator.mediaDevices
			.getUserMedia({ video: { facingMode: 'environment' } })
			.then((s) => {
				stream = s;
				$video.srcObject = s;
			})
			.catch(() => {
				frappe.msgprint(__('Could not access the camera. Check your browser permissions, or use Attach instead.'));
				close();
			});

		$overlay.find('.noviz-ai-camera-capture').on('click', () => {
			const canvas = document.createElement('canvas');
			canvas.width = $video.videoWidth;
			canvas.height = $video.videoHeight;
			canvas.getContext('2d').drawImage($video, 0, 0);

			const qualities = [0.85, 0.7, 0.55, 0.4];
			const tryQuality = (i) => {
				canvas.toBlob(
					(blob) => {
						if (!blob) return;
						if (blob.size > MAX_IMAGE_BYTES && i < qualities.length - 1) {
							tryQuality(i + 1);
							return;
						}
						const file = new File([blob], 'scan.jpg', { type: 'image/jpeg' });
						close();
						this.promptForNoteAndSend(file);
					},
					'image/jpeg',
					qualities[i]
				);
			};
			tryQuality(0);
		});
	}

	/** Real port of agent.routes.ts's own /scan flow, adapted for this
	 *  thin-plugin architecture — see api.py's scan_image() doc comment
	 *  for the full server-side path. A plain frappe.call can't carry a
	 *  binary file in its JSON args, so this is a raw fetch() with
	 *  FormData instead, matching the standard Frappe convention for a
	 *  whitelisted method that needs a real file upload (the CSRF token
	 *  header is the one thing frappe.call would otherwise add for us).
	 *  The user-visible bubble reads "[scanned image]" (+ note) rather
	 *  than the real OCR'd text — same discipline as Pro's own chat
	 *  history label for a scan turn, the actual extracted text still
	 *  reaches the model, it's just not what's shown as "what you typed". */
	sendImage(file, note) {
		this.sending = true;
		this.$sendBtn.prop('disabled', true);
		const isPdf = file && (file.type === 'application/pdf' || /\.pdf$/i.test(file.name || ''));
		const isTable = this._isTable(file);
		const label = isTable ? file.name : isPdf ? __('scanned PDF') : __('scanned image');
		this.addMessage('user', note ? `[${label}] ${note}` : `[${label}]`);
		const $thinking = this.addMessage('assistant', isTable ? __('Reading the file...') : isPdf ? __('Reading the PDF...') : __('Reading the image...'));
		const stopThinking = this._startThinking($thinking);

		const formData = new FormData();
		formData.append('image', file);
		if (note) formData.append('note', note);
		if (this.lastTurnId) formData.append('previous_turn_id', this.lastTurnId);
		formData.append('can_continue', '1');
		if (this.company) formData.append('company', this.company);

		fetch('/api/method/noviz_ai.api.scan_image', {
			method: 'POST',
			headers: { 'X-Frappe-CSRF-Token': frappe.csrf_token },
			body: formData,
		})
			.then(async (res) => {
				if (!res.ok) {
					const body = await res.json().catch(() => ({}));
					throw new Error((body._server_messages && JSON.parse(JSON.parse(body._server_messages)[0]).message) || body.exception || __('Scan failed.'));
				}
				return res.json();
			})
			.then((data) => this._untilFinal(data.message))
			.then((message) => { stopThinking(); this._renderTurnResult($thinking, message); })
			.catch((err) => {
				stopThinking();
				$thinking.html(frappe.markdown((err && err.message) || __('Scan failed.')));
			})
			.finally(() => {
				stopThinking();
				this.sending = false;
				this.$sendBtn.prop('disabled', false);
			});
	}
}

/** Support: raise a ticket for Noviz support (subject, description, up to
 *  three pictures) and follow the user's tickets, their status and Noviz
 *  support's solution. Calls noviz_ai.support (the relay's /v1/support). Text
 *  from a ticket is always shown as text. */
class NovizAISupport {
	constructor($root) {
		this.$root = $root;
		this.tab = 'new';
		this.tickets = [];
		this.pictures = [];
		this.openId = null;
		this.openTicket = null;
		this.done = '';
		this.loaded = false;
	}

	show() {
		if (!this.loaded) {
			this.loaded = true;
			this.load();
		}
		this.render();
	}

	load() {
		return frappe.call({ method: 'noviz_ai.support.tickets' }).then((r) => {
			this.tickets = r.message || [];
			this.render();
		});
	}

	render() {
		const $r = this.$root.empty();
		const $tabs = $('<div class="noviz-ai-support-tabs" role="tablist"></div>').appendTo($r);
		[['new', __('New ticket')], ['mine', __('My tickets') + (this.tickets.length ? ` (${this.tickets.length})` : '')]].forEach(([id, label]) => {
			$('<button type="button" role="tab"></button>').text(label).toggleClass('active', this.tab === id)
				.attr('aria-selected', this.tab === id)
				.on('click', () => {
					this.tab = id;
					if (id === 'new') this.done = '';
					if (id === 'mine') this.load();
					this.render();
				})
				.appendTo($tabs);
		});
		if (this.tab === 'new') this.renderForm($r);
		else this.renderTickets($r);
	}

	renderForm($r) {
		const TYPES = ['image/png', 'image/jpeg', 'image/webp'];
		const MAX_PICTURES = 3;
		const MAX_BYTES = 5 * 1024 * 1024;
		const $form = $(`<form class="noviz-ai-support-form">
			<p class="text-muted" style="margin:0">${__('Tell Noviz support about a problem: what happened, copied text, screenshots.')}</p>
			<label>${__('Subject')}<input class="form-control" name="subject" maxlength="200" required></label>
			<label>${__('Description')}<textarea class="form-control" name="description" rows="7" maxlength="10000" required
				placeholder="${__('What happened? Paste the text or a screenshot here.')}"></textarea></label>
			<div class="noviz-ai-support-pictures"><input type="file" multiple accept="${TYPES.join(',')}"></div>
			<p class="noviz-ai-support-error" hidden></p>
			<div><button type="submit" class="btn btn-primary btn-sm">${__('Raise ticket')}</button></div>
		</form>`).appendTo($r);
		const $error = $form.find('.noviz-ai-support-error');
		const $pics = $form.find('.noviz-ai-support-pictures');
		const showError = (msg) => $error.text(msg || '').prop('hidden', !msg);
		const drawPictures = () => {
			$pics.find('.noviz-ai-support-chip').remove();
			this.pictures.forEach((f, i) => {
				$('<span class="noviz-ai-support-chip"></span>').text(f.name)
					.append($('<button type="button" aria-label="Remove">×</button>').on('click', () => { this.pictures.splice(i, 1); drawPictures(); }))
					.appendTo($pics);
			});
		};
		const addFiles = (files) => {
			showError('');
			for (const f of Array.from(files || [])) {
				if (!TYPES.includes(f.type)) { showError(__('Only pictures can be attached (PNG, JPEG or WebP).')); continue; }
				if (f.size > MAX_BYTES) { showError(__('A picture is too large (5 MB at most).')); continue; }
				if (this.pictures.length >= MAX_PICTURES) { showError(__('{0} pictures at most.', [MAX_PICTURES])); break; }
				this.pictures.push(f);
			}
			drawPictures();
		};
		drawPictures();
		$pics.find('input[type=file]').on('change', (e) => { addFiles(e.target.files); e.target.value = ''; });
		$form.on('paste', (e) => {
			const files = e.originalEvent.clipboardData && e.originalEvent.clipboardData.files;
			if (files && files.length) addFiles(files);
		});
		$form.on('submit', async (e) => {
			e.preventDefault();
			const subject = $form.find('[name=subject]').val().trim();
			const description = $form.find('[name=description]').val().trim();
			if (!subject || !description) return showError(__('Subject and description are required.'));
			const $btn = $form.find('button[type=submit]').prop('disabled', true).text(__('Sending…'));
			showError('');
			try {
				const r = await frappe.call({ method: 'noviz_ai.support.raise_ticket', args: { subject, description } });
				const ticket = r.message;
				for (const p of this.pictures) await this.upload(ticket.id, p);
				this.pictures = [];
				this.done = __('Ticket #{0} raised. Noviz support will look into it.', [ticket.number]);
				this.tab = 'mine';
				await this.load();
				await this.open(ticket.id);
			} catch (err) {
				showError((err && err.message) || __('The ticket could not be raised.'));
				$btn.prop('disabled', false).text(__('Raise ticket'));
			}
		});
	}

	upload(ticketId, file) {
		const form = new FormData();
		form.append('ticket_id', ticketId);
		form.append('picture', file);
		return fetch('/api/method/noviz_ai.support.add_picture', {
			method: 'POST',
			headers: { 'X-Frappe-CSRF-Token': frappe.csrf_token },
			body: form,
		}).then(async (res) => {
			if (res.ok) return;
			const body = await res.json().catch(() => ({}));
			let message = __('A picture could not be added.');
			try {
				message = JSON.parse(JSON.parse(body._server_messages)[0]).message || message;
			} catch (e) {
				// the general message
			}
			throw new Error(message);
		});
	}

	when(s) {
		return frappe.datetime.str_to_user(frappe.datetime.convert_to_user_tz(String(s).replace('T', ' ').slice(0, 19)));
	}

	renderTickets($r) {
		const STATUS = { open: __('Open'), in_progress: __('In progress'), resolved: __('Resolved') };
		if (this.done) $('<p class="noviz-ai-support-ok"></p>').text(this.done).appendTo($r);
		if (!this.tickets.length) {
			$('<p class="text-muted"></p>').text(__('No tickets yet.')).appendTo($r);
			return;
		}
		const $table = $(`<table class="noviz-ai-support-table"><thead><tr>
			<th>#</th><th>${__('Subject')}</th><th>${__('Status')}</th><th>${__('Raised')}</th></tr></thead><tbody></tbody></table>`).appendTo($r);
		this.tickets.forEach((t) => {
			$('<tr></tr>').toggleClass('active', t.id === this.openId)
				.append($('<td></td>').text(t.number))
				.append($('<td></td>').text(t.subject))
				.append($('<td></td>').append($('<span class="noviz-ai-support-status"></span>').addClass(t.status).text(STATUS[t.status] || t.status)))
				.append($('<td></td>').text(this.when(t.createdAt)))
				.on('click', () => this.open(t.id))
				.appendTo($table.find('tbody'));
		});
		if (this.openTicket) this.renderDetail($r, this.openTicket, STATUS);
	}

	async open(id) {
		const r = await frappe.call({ method: 'noviz_ai.support.ticket', args: { ticket_id: id } });
		this.openId = id;
		this.openTicket = r.message;
		this.render();
	}

	renderDetail($r, t, STATUS) {
		const $d = $('<div class="noviz-ai-support-detail"></div>').appendTo($r);
		$('<h4></h4>').text(`#${t.number} ${t.subject}`)
			.append($('<span class="noviz-ai-support-status"></span>').addClass(t.status).text(STATUS[t.status] || t.status))
			.appendTo($d);
		$('<div class="text-muted small"></div>').text(`${__('Raised')} ${this.when(t.createdAt)} · ${__('updated')} ${this.when(t.updatedAt)}`).appendTo($d);
		$('<pre class="noviz-ai-support-text"></pre>').text(t.description).appendTo($d);
		if ((t.attachments || []).length) {
			const $thumbs = $('<div class="noviz-ai-support-thumbs"></div>').appendTo($d);
			t.attachments.forEach((a) => {
				const src = `/api/method/noviz_ai.support.picture?ticket_id=${encodeURIComponent(t.id)}&attachment_id=${encodeURIComponent(a.id)}`;
				$('<a target="_blank" rel="noopener noreferrer"></a>').attr('href', src)
					.append($('<img>').attr('src', src).attr('alt', __('Picture attached to the ticket')))
					.appendTo($thumbs);
			});
		}
		$('<h5></h5>').text(__('Solution')).appendTo($d);
		if (t.solution) $('<pre class="noviz-ai-support-text"></pre>').text(t.solution).appendTo($d);
		else $('<p class="text-muted" style="margin:0"></p>').text(__('Not yet. Noviz support will add it here.')).appendTo($d);
	}
}

/** The matches of a link field while the user types, from ERPNext's own link search (its rights and its order), in the browser's own list. */
function noviz_ai_link_search(input) {
	clearTimeout(input.novizSearch);
	input.novizSearch = setTimeout(() => {
		let doctype = input.dataset.link;
		if (!doctype) {
			// The field that names the type: in the same line, else in the form.
			const parts = input.name.split('.');
			parts[parts.length - 1] = input.dataset.linkFrom;
			const type = input.form && input.form.elements[parts.join('.')];
			doctype = type && type.value;
		}
		if (!doctype) return;
		const text = input.value;
		frappe.call({
			method: 'frappe.desk.search.search_link',
			args: { doctype, txt: text, page_length: 10 },
			callback: (r) => {
				if (input.value !== text || !input.isConnected) return;
				const found = r.message || r.results || [];
				let list = input.list;
				if (!list) {
					list = document.createElement('datalist');
					list.id = `noviz-ai-link-${++noviz_ai_link_lists}`;
					input.after(list);
					input.setAttribute('list', list.id);
					input.setAttribute('autocomplete', 'off');
				}
				list.replaceChildren(...found.map((f) => {
					const option = document.createElement('option');
					option.value = f.value;
					option.label = [f.label, f.description].filter(Boolean).join(' · ').replace(/<[^>]+>/g, '');
					return option;
				}));
			},
		});
	}, 200);
}
let noviz_ai_link_lists = 0;

// A form's values (the relay's forms): each named input; a line table's cells
// are named "<table>.<row>.<column>" and become that table's rows.
function noviz_ai_form_values(form) {
	const values = {};
	form.querySelectorAll('[name]').forEach((el) => {
		if (el.disabled) return;
		const value = el.type === 'checkbox' ? (el.checked ? 1 : 0) : el.value;
		const parts = el.name.split('.');
		if (parts.length === 3) {
			const rows = (values[parts[0]] = values[parts[0]] || []);
			const row = (rows[Number(parts[1])] = rows[Number(parts[1])] || {});
			row[parts[2]] = value;
		} else {
			values[el.name] = value;
		}
	});
	Object.keys(values).forEach((k) => {
		if (Array.isArray(values[k])) values[k] = values[k].filter(Boolean);
	});
	return values;
}
