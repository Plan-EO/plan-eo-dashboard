<script lang="ts">
	import * as maplibregl from 'maplibre-gl';
	import type { Map } from 'maplibre-gl';
	import { createEventDispatcher, onDestroy } from 'svelte';
	import type { PointProperties } from '$lib/types';
	import { formatItalicText, formatDropdownText } from '../utils/textFormatter';
	import { getColormapGradientCss, getColormapColorCss } from '../utils/geoTiffProcessor';
	import { NOT_REPORTED_LABEL, NOT_REPORTED_COLOR, NOT_REPORTED_BADGE_STYLE, isPrevalenceNotReported, notReportedNoteHtml } from '../utils/prevalenceDisplay';

	// Props
	export let map: Map | null = null;
	export let coordinates: [number, number] | null = null;
	export let properties: PointProperties | null = null;
	export let visible = false;
	// Optional second tab for a study popup: the raster popup's properties at the
	// study's location (see buildRasterPopupProps in Map.svelte). While it's being
	// fetched, rasterTabLoading shows the tab with "Loading…"; if it ends up null
	// the tab bar goes away. With neither, the popup is the plain study popup.
	export let rasterTab: any | null = null;
	export let rasterTabLoading = false;
	// For a raster popup that opened with the value alone: the final prevalence label
	// (value with CI), applied in place when it arrives.
	export let prevalenceOverride: string | null = null;

	// Which tab is showing; reset to the study tab for each new popup.
	let activeTab: 'study' | 'raster' = 'study';

	// Event dispatcher for popup close
	const dispatch = createEventDispatcher();

	// Map.svelte re-creates this component for each new popup (it sits in an {#if} on the
	// popup's coordinates). Without this, the destroyed instance's MapLibre popup and its
	// document "click outside" listener would linger, and that listener would close things
	// out from under the next popup on the following click.
	onDestroy(() => cleanup());

	// Local popup instance
	let popup: maplibregl.Popup | null = null;
	let overlayElement: any = null;
	let clickMarker: maplibregl.Marker | null = null;

	// Create or update popup when data changes
	$: if (map && coordinates && properties && visible) {
		showPopup();
	} else if (popup) {
		cleanup();
	}

	function showPopup() {
		cleanup();

		if (!map || !coordinates || !properties) return;

		createOverlay();

		// Place a small dot at the click location so it stays visible when the popup is moved
		if (properties.layerType) {
			const dotEl = document.createElement('div');
			dotEl.style.cssText =
				'width:10px;height:10px;border-radius:50%;background:#ef4444;border:2px solid white;box-shadow:0 1px 4px rgba(0,0,0,0.5);pointer-events:none;';
			clickMarker = new maplibregl.Marker({ element: dotEl })
				.setLngLat(coordinates)
				.addTo(map);
		}

		activeTab = 'study';

		// Create new popup
		popup = new maplibregl.Popup({
			closeButton: true,
			closeOnClick: false,
			maxWidth: '360px',
			className: 'study-point-popup',
			offset: 12
		})
			.setLngLat(coordinates)
			.setHTML(buildContent())
			.addTo(map);

		// Make popup draggable after it is rendered
		requestAnimationFrame(() => {
			if (popup) makePopupDraggable(popup);
			if (popup) setupFootnoteToggle(popup);
			if (popup) setupTabSwitching(popup);
		});

		// A real close (× button) tells the parent. cleanup() detaches this first, so
		// removing the old popup to show a new one doesn't look like a user close (which
		// would make the parent drop the new popup's pending raster data).
		const onClose = () => {
			cleanup();
			visible = false;
			dispatch('close');
		};
		popup.on('close', onClose);
		(popup as any)._onClose = onClose;
	}

	// Refresh the open popup's content when the raster tab's state changes (it's
	// fetched after the popup opens). setHTML keeps the content box, so dragging and
	// the tab click listener survive; footnote toggles are re-attached.
	$: if (popup) refreshContent(rasterTab, rasterTabLoading, prevalenceOverride);

	function refreshContent(_tab: unknown, _loading: boolean, _override: string | null) {
		if (!popup || !properties) return;
		if (!rasterTab && !rasterTabLoading) activeTab = 'study';
		popup.setHTML(buildContent());
		setupFootnoteToggle(popup);
	}

	// Study popups with raster data at the same spot get Study | Raster tabs (just one
	// kind of data: the plain popup, no tab bar). Each tab reuses createPopupContent.
	function buildContent(): string {
		if (!properties) return '';
		const mainProps =
			properties.layerType && prevalenceOverride
				? { ...properties, prevalence: prevalenceOverride }
				: properties;
		const studyHtml = createPopupContent(mainProps);
		const hasRasterTab = !properties.layerType && (rasterTab || rasterTabLoading);
		if (!hasRasterTab) return studyHtml;

		const rasterHtml = rasterTab
			? createPopupContent(rasterTab)
			: '<div class="popup-tab-loading">Loading raster value…</div>';
		const tab = (id: 'study' | 'raster', label: string) =>
			`<button type="button" role="tab" class="popup-tab${activeTab === id ? ' active' : ''}" data-tab="${id}" aria-selected="${activeTab === id}">${label}</button>`;
		return `
      <div class="popup-tabs" role="tablist" aria-label="Data at this location">
        ${tab('study', 'Study')}${tab('raster', 'Raster')}
      </div>
      <div class="popup-tab-panel" data-panel="study"${activeTab === 'study' ? '' : ' hidden'}>${studyHtml}</div>
      <div class="popup-tab-panel" data-panel="raster"${activeTab === 'raster' ? '' : ' hidden'}>${rasterHtml}</div>`;
	}

	// One delegated listener on the popup element, so it keeps working after setHTML.
	function setupTabSwitching(p: maplibregl.Popup) {
		const el = p.getElement();
		if (!el) return;
		const onClick = (e: MouseEvent) => {
			const btn = (e.target as HTMLElement).closest<HTMLElement>('.popup-tab');
			if (!btn) return;
			e.stopPropagation();
			activeTab = btn.dataset.tab === 'raster' ? 'raster' : 'study';
			el.querySelectorAll<HTMLElement>('.popup-tab').forEach((b) => {
				const on = b.dataset.tab === activeTab;
				b.classList.toggle('active', on);
				b.setAttribute('aria-selected', String(on));
			});
			el.querySelectorAll<HTMLElement>('.popup-tab-panel').forEach((panel) => {
				panel.hidden = panel.dataset.panel !== activeTab;
			});
		};
		el.addEventListener('click', onClick);
		(p as any)._tabCleanup = () => el.removeEventListener('click', onClick);
	}

	function makePopupDraggable(p: maplibregl.Popup) {
		const el = p.getElement();
		if (!el) return;

		const content = el.querySelector('.maplibregl-popup-content') as HTMLElement | null;
		if (!content) return;

		content.style.cursor = 'grab';

		let dragging = false;
		let detached = false;
		let startMouseX = 0, startMouseY = 0;
		let startElX = 0, startElY = 0;

		const onMouseDown = (e: MouseEvent) => {
			if ((e.target as HTMLElement).closest('.maplibregl-popup-close-button, .popup-tab')) return;
			e.preventDefault();
			e.stopPropagation();
			dragging = true;
			content!.style.cursor = 'grabbing';

			if (!detached) {
				// Freeze the popup in screen space on first drag
				const rect = el.getBoundingClientRect();
				el.style.position = 'fixed';
				el.style.left = `${rect.left}px`;
				el.style.top = `${rect.top}px`;
				el.style.transform = 'none';
				el.style.margin = '0';
				el.style.zIndex = '10000';
				// Hide the directional tip since the popup is now floating freely
				const tip = el.querySelector('.maplibregl-popup-tip') as HTMLElement | null;
				if (tip) tip.style.display = 'none';
				detached = true;
			}

			startMouseX = e.clientX;
			startMouseY = e.clientY;
			startElX = parseFloat(el.style.left) || 0;
			startElY = parseFloat(el.style.top) || 0;
		};

		const onMouseMove = (e: MouseEvent) => {
			if (!dragging) return;
			el.style.left = `${startElX + e.clientX - startMouseX}px`;
			el.style.top = `${startElY + e.clientY - startMouseY}px`;
		};

		const onMouseUp = () => {
			dragging = false;
			if (content) content.style.cursor = 'grab';
		};

		content.addEventListener('mousedown', onMouseDown);
		document.addEventListener('mousemove', onMouseMove);
		document.addEventListener('mouseup', onMouseUp);

		(p as any)._dragCleanup = () => {
			content!.removeEventListener('mousedown', onMouseDown);
			document.removeEventListener('mousemove', onMouseMove);
			document.removeEventListener('mouseup', onMouseUp);
		};
	}

	// Click-to-toggle for the footnote "i" info icon (was a hover/focus-only CSS
	// tooltip, which could get stuck open once the icon received focus).
	function setupFootnoteToggle(p: maplibregl.Popup) {
		// Idempotent: content can be re-rendered (raster tab arriving), so drop any
		// listeners from a previous call before attaching to the current icons.
		(p as any)._footnoteCleanup?.();
		const el = p.getElement();
		if (!el) return;

		const icons = el.querySelectorAll<HTMLElement>('.footnote-info-icon');
		const cleanupFns: (() => void)[] = [];

		icons.forEach((icon) => {
			const tooltip = icon.querySelector<HTMLElement>('.footnote-tooltip');
			if (!tooltip) return;

			const onIconClick = (e: MouseEvent) => {
				e.preventDefault();
				e.stopPropagation();
				tooltip.classList.toggle('visible');
			};
			icon.addEventListener('click', onIconClick);
			cleanupFns.push(() => icon.removeEventListener('click', onIconClick));
		});

		(p as any)._footnoteCleanup = () => {
			cleanupFns.forEach((fn) => fn());
		};
	}

	function createOverlay() {
		if (!map) return;

		// Add document-level click listener to detect clicks outside popup
		const handleDocumentClick = (e: MouseEvent) => {
			// Check if the click target is inside the popup content
			const popupContent = document.querySelector('.maplibregl-popup-content');
			const popupContainer = document.querySelector('.maplibregl-popup');

			if (
				popupContent &&
				(popupContent.contains(e.target as Node) ||
					(popupContainer && popupContainer.contains(e.target as Node)))
			) {
				// Click is inside popup, don't close it
				return;
			}

			// Click is outside popup, close it
			closePopup();
		};

		// Use requestAnimationFrame to ensure the popup is rendered before adding click listener
		// This prevents immediate closure on the same click that opened the popup
		requestAnimationFrame(() => {
			document.addEventListener('click', handleDocumentClick);
		});

		// Store the handler function so we can remove it later
		overlayElement = { handleDocumentClick } as any;
	}

	function closePopup() {
		cleanup();
		visible = false;
		dispatch('close');
	}

	function cleanup() {
		if (popup) {
			(popup as any)._dragCleanup?.();
			(popup as any)._footnoteCleanup?.();
			(popup as any)._tabCleanup?.();
			popup.off('close', (popup as any)._onClose);
			popup.remove();
			popup = null;
		}
		if (clickMarker) {
			clickMarker.remove();
			clickMarker = null;
		}
		if (overlayElement?.handleDocumentClick) {
			document.removeEventListener('click', overlayElement.handleDocumentClick);
			overlayElement = null;
		}
	}

	function createPopupContent(props: PointProperties): string {
		console.log('MapPopover: Creating popup content with properties:', props);
		if (!props) {
			console.error('MapPopover: No properties provided!');
			return '<div class="popup-content">No data available</div>';
		}
		// Color is based on PREV (decimal 0-1). Label comes from the Prevalence column (includes CI).
		const prevalencePercent =
			typeof props.prevalenceValue === 'number' && isFinite(props.prevalenceValue)
				? props.prevalenceValue * 100
				: 0;
		// A study without a reported prevalence (blank Prevalence/PREV) says so rather
		// than falling back to PREV, which would read as 0%.
		const notReported = !props.layerType && isPrevalenceNotReported(props);
		const prevalenceLabel = notReported
			? NOT_REPORTED_LABEL
			: (props.prevalence && props.prevalence.trim()) || prevalencePercent.toFixed(2) + '%';

		// For raster popovers, color the prevalence badge to match the layer's
		// actual current color scale/orientation instead of a fixed scheme
		// (point/study popups have no associated raster color scale, so they
		// keep the fixed low/medium/high/very-high scheme below).
		const prevalenceColor = props.layerType
			? getColormapColorCss(
					prevalencePercent,
					[props.rescaleMin ?? 0, props.rescaleMax ?? 11],
					props.colormap,
					props.colormapReversed
				)
			: notReported
				? NOT_REPORTED_COLOR
				: getPrevalenceColor(props.prevalenceValue);

		// Format pathogen name with italic support
		const pathogenFormatted = formatItalicText(props.pathogen);

		// Use heading as title (with italic formatting)
		const title = formatItalicText(props.heading);
		const subtitle = formatItalicText(props.subheading);

		// Decide whether to show the source link (hide for raster popovers or invalid links)
		const showSourceLink = Boolean(
			props.source &&
				props.source.trim() &&
				props.source.trim() !== 'Raster Layer' &&
				props.hyperlink &&
				props.hyperlink.trim() &&
				props.hyperlink.trim() !== '#'
		);

		const colorBar = props.layerType
			? createColorBarHTML(props.rescaleMin ?? 0, props.rescaleMax ?? 11, props.colormap, props.colormapReversed)
			: '';

		return `
      <div class="popup-content">
        <h3 class="popup-title">
          <span class="pathogen-name">
            ${title}
          </span>
        </h3>
        ${
					subtitle && subtitle.trim()
						? `<div class="popup-subtitle">${subtitle}${
								props.footnoteDetail && props.footnoteDetail.trim()
									? `<span class="footnote-info-icon" tabindex="0">
                    <svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="12" y1="16" x2="12" y2="12" stroke-width="3.25"/><line x1="12" y1="8" x2="12.01" y2="8" stroke-width="3.25"/></svg>
                    <span class="footnote-tooltip">${props.footnoteDetail}</span>
                  </span>`
									: ''
							}</div>`
						: ''
				}

        <div class="popup-section">
          ${props.layerType !== 'Risk Factor' ? `
          <div class="info-row">
            <div class="info-label">Pathogen:</div>
            <div class="info-value">${pathogenFormatted}</div>
          </div>` : ''}
					<div class="info-row">
						<div class="info-label">Prevalence (%):</div>
            <div class="info-value">
              <span class="prevalence-badge" style="background-color: ${prevalenceColor};${notReported ? NOT_REPORTED_BADGE_STYLE : ''}">
				${prevalenceLabel}
              </span>${notReported ? notReportedNoteHtml() : ''}
            </div>
          </div>
          ${colorBar}
          ${props.layerType !== 'Risk Factor' ? `
          <div class="info-row">
            <div class="info-label">Age Range:</div>
            <div class="info-value">${formatDropdownText(props.ageRange)}</div>
          </div>
          <div class="info-row">
            <div class="info-label">Syndrome:</div>
            <div class="info-value">${formatDropdownText(props.syndrome)}</div>
          </div>` : ''}
          <div class="info-row">
            <div class="info-label">Location:</div>
            <div class="info-value">${formatItalicText(props.location)}</div>
          </div>
        </div>

        <div class="popup-section">
          <div class="info-row">
            <div class="info-label">Duration:</div>
            <div class="info-value">${formatItalicText(props.duration)}</div>
          </div>
          <div class="info-row">
            <div class="info-label">Design:</div>
            <div class="info-value">
              <span class="design-indicator-inline" style="background-color: ${getDesignColor(props.design)}"></span>
              ${formatItalicText(props.design)}
            </div>
          </div>
        </div>

        ${
					props.footnote && props.footnote.trim()
						? `
        <div class="popup-footnote">
          <small>${formatItalicText(props.footnote)}</small>
        </div>
        `
						: ''
				}

				${
					showSourceLink
						? `<div class="popup-footer">
					<a href="${props.hyperlink}" target="_blank" class="source-link">
						${props.source}
						<svg xmlns="http://www.w3.org/2000/svg" width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
							<path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"></path>
							<polyline points="15 3 21 3 21 9"></polyline>
							<line x1="10" y1="14" x2="21" y2="3"></line>
						</svg>
					</a>
				</div>`
						: ''
				}
      </div>
    `;
	}

	// Build inline color bar HTML for raster popups, reflecting the layer's
	// actual currently-selected color scale and orientation (not a hardcoded
	// viridis bar) -- see LayerManager.svelte's color-scale picker.
	function createColorBarHTML(
		minVal: number,
		maxVal: number,
		colormap?: string,
		reversed?: boolean
	): string {
		const gradientCss = getColormapGradientCss(colormap, reversed);

		const numTicks = 5;
		const ticksHTML = Array.from({ length: numTicks }, (_, i) => {
			const frac = i / (numTicks - 1);
			const val = Math.round((minVal + (maxVal - minVal) * frac) * 10) / 10;
			return `<div style="position:absolute;left:${frac * 100}%;transform:translateX(-50%);display:flex;flex-direction:column;align-items:center;">
				<div style="width:1px;height:5px;background:#888;"></div>
				<div style="font-size:10px;color:#666;white-space:nowrap;margin-top:1px;">${val}%</div>
			</div>`;
		}).join('');

		return `
			<div style="margin-top:12px;padding-bottom:10px;border-bottom:1px solid #eee;margin-bottom:8px;">
				<div style="height:14px;border-radius:3px;border:1px solid #ddd;background:${gradientCss};"></div>
				<div style="position:relative;height:22px;margin-top:2px;">${ticksHTML}</div>
			</div>`;
	}

	// Helper function to get color based on prevalence value
	function getPrevalenceColor(prevalence: number): string {
		if (prevalence < 0.1) return '#4daf4a'; // Low: green
		if (prevalence < 0.3) return '#ff7f00'; // Medium: orange
		if (prevalence < 0.5) return '#E4581C'; // High: lighter red
		return '#e41a1c'; // Very high: red
	}

	// Helper function to get design color
	function getDesignColor(design: string): string {
		// Design type color mapping (consistent with map dots)
		const designColors: { [key: string]: string } = {
			Surveillance: '#FFE5B4', // Pastel Orange
			'Intervention Trial': '#B7EFC5', // Pastel Green
			'Case-Control': '#FFB3C6', // Pastel Red
			Cohort: '#9197FF', // Pastel Blue
			'Cross-Sectional': '#E6B3FF', // Pastel Purple
			'Other: Cohort': '#9197FF', // Same as Cohort
			'Other: Mixed Design': '#C0C0C0' // Light Gray
		};
		return designColors[design] || '#C0C0C0'; // Default to gray if not found
	}
</script>

<style>
	/* These styles will be applied to the popup via the popup class */
	:global(.study-point-popup) {
		font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, Cantarell,
			'Open Sans', 'Helvetica Neue', sans-serif;
	}

	:global(.study-point-popup .maplibregl-popup-content) {
		padding: 15px;
		border-radius: 8px;
		box-shadow: 0 2px 10px rgba(0, 0, 0, 0.1);
	}

	:global(.maplibregl-popup-close-button) {
		width: 30px;
		height: 30px;
		font-size: 18px;
		border-radius: 8px;
	}
	:global(.popup-tabs) {
		display: flex;
		gap: 4px;
		/* Equal side margins (the right one clears the close button) keep the tabs centered */
		margin: 0 36px 12px 36px;
		padding: 3px;
		background: #f1f3f5;
		border-radius: 8px;
	}

	:global(.popup-tab) {
		flex: 1;
		padding: 6px 10px;
		border: 0;
		border-radius: 6px;
		background: transparent;
		color: #6b7280;
		font-size: 13px;
		font-weight: 600;
		cursor: pointer;
	}

	:global(.popup-tab.active) {
		background: #ffffff;
		color: #1f2937;
		box-shadow: 0 1px 2px rgba(0, 0, 0, 0.12);
	}

	:global(.popup-tab-loading) {
		padding: 16px 0;
		color: #666;
		font-size: 13px;
		font-style: italic;
		text-align: center;
	}

	:global(.popup-title) {
		display: flex;
		justify-content: space-between;
		align-items: center;
		margin: 0 0 10px 0;
		padding-bottom: 8px;
		border-bottom: 1px solid #eee;
		font-size: 16px;
		font-weight: 600;
	}

	:global(.pathogen-name) {
		color: #333;
	}

	:global(.pathogen-name em) {
		font-style: italic;
		font-weight: 500;
	}

	:global(.popup-subtitle) {
		font-size: 14px;
		color: #666;
		margin: -5px 0 10px 0;
		font-style: italic;
	}

	:global(.popup-footnote) {
		margin-top: 10px;
		padding-top: 8px;
		border-top: 1px solid #eee;
		color: #666;
		font-size: 12px;
		line-height: normal;
		display: flex;
		align-items: center;
		gap: 4px;
	}

	:global(.footnote-info-icon) {
		position: relative;
		display: inline-flex;
		align-items: center;
		flex-shrink: 0;
		margin-left: 3px;
		color: #000;
		cursor: pointer;
	}

	:global(.footnote-tooltip.visible) {
		display: block;
	}

	:global(.footnote-tooltip) {
		display: none;
		position: absolute;
		bottom: calc(100% + 6px);
		right: 0;
		width: 220px;
		background: #333;
		color: #fff;
		font-size: 11px;
		font-style: italic;
		line-height: 1.4;
		padding: 6px 8px;
		border-radius: 4px;
		white-space: normal;
		z-index: 10;
	}

	:global(.footnote-tooltip::after) {
		content: '';
		position: absolute;
		top: 100%;
		right: 4px;
		border: 5px solid transparent;
		border-top-color: #333;
	}

	:global(.popup-footnote em) {
		font-style: italic;
	}

	:global(.prevalence-badge) {
		display: inline-block;
		padding: 2px 8px;
		margin-right: 10px;
		border-radius: 12px;
		color: white;
		font-size: 13px;
		font-weight: 600;
	}

	:global(.popup-section) {
		margin-bottom: 12px;
	}

	:global(.info-row) {
		display: flex;
		margin-bottom: 6px;
		font-size: 14px;
	}

	:global(.info-label) {
		flex: 0 0 112px;
		font-weight: 500;
		color: #666;
	}

	:global(.info-value) {
		flex: 1;
		color: #333;
	}

	:global(.popup-footer) {
		padding-top: 8px;
		margin-top: 8px;
		border-top: 1px solid #eee;
		font-size: 13px;
	}

	:global(.source-link) {
		display: flex;
		align-items: center;
		gap: 4px;
		color: #0066cc;
		text-decoration: none;
		font-size: 13px;
	}

	:global(.source-link:hover) {
		text-decoration: underline;
	}

	:global(.design-indicator-inline) {
		display: inline-block;
		width: 10px;
		height: 10px;
		border-radius: 50%;
		margin-right: 6px;
		border: 1px solid rgba(0, 0, 0, 0.2);
	}
</style>
