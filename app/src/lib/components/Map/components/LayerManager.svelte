<script lang="ts">
	import { fly, slide } from 'svelte/transition';
	import { get } from 'svelte/store';
	import {
		pathogens,
		ageGroups,
		syndromes,
		selectedPathogens,
		selectedAgeGroups,
		selectedSyndromes,
		ageGroupValToLab,
		syndromeValToLab,
		pathogenLabToVal,
		ageGroupCounts,
		syndromeCounts,
		pathogenCounts,
		visualizationType,
		autoVisibleRasterLayers,
		rasterVisualizationEnabled,
		rasterLayers,
		updateRasterLayerIsActive,
		updateRasterLayerVisibility,
		updateRasterLayerColormap,
		AVAILABLE_COLORMAPS,
		clearFilterCache,
		handleFilterChange,
		mapInstance,
		filteredPointsData,
		applyDataPointsVisibility,
		dataPointsVisible as dataPointsVisibleStore,
		pointsAddedToMap,
		initFilterRasterConnection,
		loadRasterLayersFromConfig,
		loadFilterRasterMappings
	} from '../store';
	import { formatDropdownText, parseIndentationPrefix, sortByValField } from '../utils/textFormatter';
	import { getColormapGradientCss, DEFAULT_COLORMAP } from '../utils/geoTiffProcessor';
	import type { VisualizationType } from '../store';
	import type { RasterLayer } from '$lib/types';
	import { onMount, onDestroy } from 'svelte';
	import { goto } from '$app/navigation';

	// Panel state
	let collapsed = false;
	let pathogensExpanded = false;
	// Whether the active pathogen's Age Group / Syndrome / Display panel is open.
	// Can be closed on its own once a layer is added, leaving the dots on the map.
	let pathogenConfigExpanded = false;
	let riskFactorsExpanded = false;
	let rfOpenSubcategory = ''; // which sub-category is vertically expanded
	let rfOpenGroup = ''; // which third-level group (e.g. "Floor type") is expanded within it
	let activeLayersExpanded = true;
	let expandedLayerDetails = new Set<string>();

	// Color scale picker for raster layers -- rendered as a fixed-position
	// floating menu (not a nested CSS dropdown) because the Active Layers
	// panel clips overflow and uses backdrop-blur, which would otherwise
	// clip or trap an absolutely-positioned dropdown-content list.
	let colorScaleOpenFor: string | null = null;
	// Exactly one of top/bottom is set: the menu opens below its trigger, or above it
	// when there's not enough room below.
	let colorScalePos: { top?: number; bottom?: number; left: number; width: number; maxHeight: number } = {
		top: 0,
		left: 0,
		width: 0,
		maxHeight: 420
	};
	let colorScaleMenuEl: HTMLUListElement | null = null;

	function toggleColorScaleDropdown(layerId: string, e: MouseEvent) {
		e.stopPropagation();
		if (colorScaleOpenFor === layerId) {
			colorScaleOpenFor = null;
			return;
		}
		const rect = (e.currentTarget as HTMLElement).getBoundingClientRect();
		// Cap the menu's height to the room actually available -- it's position:fixed,
		// so anything past the viewport edge can't be reached by scrolling the page,
		// only by scrolling inside the menu (which needs a max-height that truly fits).
		// Open downward if there's reasonable room below (or more than above);
		// otherwise open upward. Never taller than the space on the chosen side.
		const gap = 4;
		const margin = 16;
		const spaceBelow = window.innerHeight - rect.bottom - gap - margin;
		const spaceAbove = rect.top - gap - margin;
		const openDown = spaceBelow >= 200 || spaceBelow >= spaceAbove;
		colorScalePos = {
			...(openDown ? { top: rect.bottom + gap } : { bottom: window.innerHeight - rect.top + gap }),
			left: rect.left,
			width: rect.width,
			maxHeight: Math.max(0, Math.min(420, openDown ? spaceBelow : spaceAbove))
		};
		colorScaleOpenFor = layerId;
	}

	// Svelte action: cap an element's height to the space left between its top and the
	// bottom of the viewport, so its content can scroll instead of being cut off. Same
	// idea as the color-scale menu's max-height. Re-measures on window resize and when
	// `watch` (the surrounding panel column) changes size, e.g. the Layer Manager panel
	// above collapsing/expanding or layer details opening/closing.
	function fitToViewport(node: HTMLElement, watch?: HTMLElement | null) {
		const update = () => {
			const top = node.getBoundingClientRect().top;
			node.style.maxHeight = `${Math.max(120, window.innerHeight - top - 16)}px`;
		};
		const observer = new ResizeObserver(update);
		observer.observe(watch ?? node);
		window.addEventListener('resize', update);
		update();
		return {
			// `watch` can still be unset on first render (bind:this resolves later)
			update(newWatch?: HTMLElement | null) {
				observer.disconnect();
				observer.observe(newWatch ?? node);
				update();
			},
			destroy() {
				observer.disconnect();
				window.removeEventListener('resize', update);
			}
		};
	}
	let leftColumnEl: HTMLDivElement | null = null;

	function handleColorScaleDocumentClick(e: MouseEvent) {
		if (colorScaleOpenFor && colorScaleMenuEl && !colorScaleMenuEl.contains(e.target as Node)) {
			colorScaleOpenFor = null;
		}
	}

	// Risk Factors sub-category definitions — built dynamically from loaded raster config.
	// panelHeading = sub-category, panelSubheading = item. Layers with a panelSubheading2
	// are a third level: they're listed under their panelSubheading as a group label
	// (e.g. Floor type -> Natural / Rudimentary / Finished).
	type RFLayerEntry = {
		storeName: string;
		display: string;
		group?: string;
		description?: string;
		// Position among the sub-category's direct children (its group headers and any
		// ungrouped items), and within the layer's group -- where guide lines start/stop.
		topFirst?: boolean;
		topLast?: boolean;
		groupFirst?: boolean;
		groupLast?: boolean;
	};
	function buildRFSubcategories(layers: Map<string, RasterLayer>): Array<{id: string; label: string; layers: RFLayerEntry[]}> {
		const ordered: string[] = [];
		const grouped = new Map<string, {id: string; label: string; layers: RFLayerEntry[]}>();
		for (const layer of layers.values()) {
			if (layer.layerMetadata?.type !== 'Risk Factor') continue;
			if (layer.sourceUrl.endsWith('_SE.tif')) continue;
			const ph = layer.layerMetadata?.panelHeading;
			const ps = layer.layerMetadata?.panelSubheading;
			const ps2 = layer.layerMetadata?.panelSubheading2;
			if (!ph || !ps) continue;
			if (!grouped.has(ph)) {
				const id = ph.toLowerCase().replace(/\s+/g, '-').replace(/[^a-z0-9-]/g, '');
				grouped.set(ph, { id, label: ph, layers: [] });
				ordered.push(ph);
			}
			grouped.get(ph)!.layers.push({
				storeName: layer.name,
				display: ps2 ?? ps,
				group: ps2 ? ps : undefined,
				description: layer.layerMetadata?.layerDescription
			});
		}
		const subs = ordered.map((ph) => grouped.get(ph)!);
		for (const sub of subs) {
			const L = sub.layers;
			// A direct child is an ungrouped item or the first layer of a group (its header row)
			const top = L.map((l, i) => (!l.group || l.group !== L[i - 1]?.group ? i : -1)).filter((i) => i >= 0);
			top.forEach((i, k) => {
				L[i].topFirst = k === 0;
				L[i].topLast = k === top.length - 1;
			});
			L.forEach((l, i) => {
				if (!l.group) return;
				l.groupFirst = l.group !== L[i - 1]?.group;
				l.groupLast = l.group !== L[i + 1]?.group;
			});
		}
		return subs;
	}
	$: rfSubcategories = buildRFSubcategories($rasterLayers);

	// Guide lines in the Risk Factors panel ("focus" style): lines run from the deepest
	// open level to its children -- from an open sub-category's circle to its groups
	// (or items), or, once a group is open, from that group to its items only.
	// GUIDE_TICK = length of each horizontal branch; GUIDE_GAP = space between a branch
	// and the row's text. Indentation is derived from them, so it doesn't change when
	// the lines move.
	const GUIDE_TICK = 8;
	const GUIDE_GAP = 4;
	const GUIDE_X1 = 16 + 7 / 2; // centre of the sub-category circle (pl-4 + half of its 7px)
	const GUIDE_CHILD_PAD = GUIDE_X1 + GUIDE_TICK + GUIDE_GAP; // indent of groups / ungrouped items
	const GUIDE_X2 = GUIDE_CHILD_PAD + 3; // group-level line, just in from the group label
	const GUIDE_ITEM_PAD = GUIDE_X2 + GUIDE_TICK + GUIDE_GAP; // indent of a group's items
	// How far the first segment reaches up to meet its parent: from below the
	// sub-category circle, or from just under the group label.
	const GUIDE_LEAD_SUB = 11;
	const GUIDE_LEAD_GROUP = 6;
	function guideStyles(x: number, first: boolean | undefined, last: boolean | undefined, lead: number) {
		return {
			vertical: `left: ${x - 0.5}px; top: ${first ? -lead : 0}px; bottom: ${last ? '50%' : '0'};`,
			tick: `left: ${x - 0.5}px; top: 50%; width: ${GUIDE_TICK}px;`
		};
	}

	// Derive section titles from layer metadata so the Excel Layer_Manager column controls them
	$: pathogenSectionTitle = Array.from($rasterLayers.values())
		.find(l => l.layerMetadata?.type === 'Pathogen')
		?.layerMetadata?.layerManagerCategory ?? 'Pathogens';
	$: rfSectionTitle = Array.from($rasterLayers.values())
		.find(l => l.layerMetadata?.type === 'Risk Factor')
		?.layerMetadata?.layerManagerCategory ?? 'Risk Factors';

	// Find the display label + subcategory name for a raster layer by its config `name`
	function findLayerDef(layerName: string): { display: string; subtitle: string } | undefined {
		for (const sub of rfSubcategories) {
			const found = sub.layers.find((l) => l.storeName === layerName);
			if (found) {
				return { display: found.group ? `${found.group}: ${found.display}` : found.display, subtitle: sub.label };
			}
		}
		return undefined;
	}

	// Active pathogen drives whether the config panel is shown
	let activePathogen = '';

	// Config panel state
	let lmAgeGroup = '';
	let lmSyndrome = '';
	let lmVisualizationType: VisualizationType = 'dots';
	let dataPointsToggled = false;
	let rasterToggled = false;

	// Load raster layer config and filter→raster mappings at startup
	// (rasterLayers/filterToRasterMappings stores start empty until this resolves)
	onMount(() => {
		loadRasterLayersFromConfig();
		loadFilterRasterMappings();
		document.addEventListener('click', handleColorScaleDocumentClick);
	});

	// Take ownership of display state on startup
	let _mapInitialized = false;
	let _filterRasterUnsubscribe: (() => void) | null = null;

	$: if ($mapInstance && !_mapInitialized) {
		_mapInitialized = true;

		// Dots is the default display mode
		visualizationType.set('dots');
		lmVisualizationType = 'dots';

		// Disable raster auto-show immediately so URL-restored filters don't trigger rasters
		rasterVisualizationEnabled.set(false);

		// NOTE: this used to also clear selectedPathogens/AgeGroups/Syndromes here and
		// fire an un-awaited handleFilterChange() ("clear filter state restored from the
		// URL"). That's dead defensively: parseUrlFilters is only ever called with
		// applyFilterStores: false (see MapInitializer.ts), so URL params never reach
		// these stores in the first place — the only thing that can already be sitting
		// in them at this point is dataLoader.ts's own legitimate auto-applied defaults
		// (Campylobacter + PSAC + Diarrhea). Clearing-then-fire-and-forget-updating here
		// raced applyDefaults() below: if points were already added by the time this ran,
		// the stray handleFilterChange() could apply the just-cleared (unfiltered) state
		// to the map *after* applyDefaults() finished, leaving clusters showing
		// unfiltered data despite the UI reporting the correct filter. Removed.

		// Strip filter params from the URL through SvelteKit's router (keep style/center/zoom)
		if (typeof window !== 'undefined') {
			const url = new URL(window.location.href);
			url.searchParams.delete('p');
			url.searchParams.delete('a');
			url.searchParams.delete('s');
			goto(url.toString(), { replaceState: true, keepFocus: true, noScroll: true });
		}

		// Wire up the filter→raster connection so Layer Manager selections auto-show rasters
		_filterRasterUnsubscribe = initFilterRasterConnection();
	}

	// Hide data points as soon as they are added to the map (gate on mapInstance so it's ready)
	let _pointsHidden = false;
	$: if ($pointsAddedToMap && $mapInstance && !_pointsHidden) {
		_pointsHidden = true;
		dataPointsVisibleStore.set(false);
		applyDataPointsVisibility($mapInstance, false);
	}

	// Apply default selection once data points are ready
	let _defaultsApplied = false;
	$: if (_pointsHidden && !_defaultsApplied) {
		_defaultsApplied = true;
		applyDefaults();
	}

	async function applyDefaults() {
		pathogensExpanded = true;
		await activatePathogen('Rotavirus');
		await selectAgeGroup('01_Age_PSAC');
		await selectSyndrome('02_Synd_Diar');
		// Wait for any subscriber-triggered handleFilterChange calls (pie chart symbol
		// generation) to finish before making the layer visible.
		await new Promise(r => setTimeout(r, 400));
		// [Monitor] Confirm the default filters (Rotavirus + PSAC + Diarrhea)
		// have actually narrowed the data by the time the layer becomes visible,
		// rather than still reflecting a broader/unfiltered intermediate state —
		// suspected cause of inflated landing dot counts. Remove once root-caused.
		console.log(
			`[Monitor] applyDefaults: about to show layer with ${get(filteredPointsData)?.features?.length} features`
		);
		toggleDataPoints();
	}

	onDestroy(() => {
		_filterRasterUnsubscribe?.();
		document.removeEventListener('click', handleColorScaleDocumentClick);
	});

	$: hasRaster = $autoVisibleRasterLayers.size > 0;

	type ActiveLayer = {
		id: string;
		type: 'pathogen' | 'raster';
		displayName: string;
		subtitle: string;
		onRemove: () => void;
	};

	$: activeLayers = [
		...(layerAdded && dataPointsToggled && activePathogen
			? ([{
					id: 'pathogen-layer',
					type: 'pathogen' as const,
					displayName: formatDropdownText(activePathogen),
					subtitle: [
						lmAgeGroup && parseIndentationPrefix($ageGroupValToLab.get(lmAgeGroup) || lmAgeGroup).text,
						lmSyndrome && parseIndentationPrefix($syndromeValToLab.get(lmSyndrome) || lmSyndrome).text
					]
						.filter(Boolean)
						.join(' · ') || 'All ages / All syndromes',
					onRemove: removeLayer
				}] satisfies ActiveLayer[])
			: []),
		...Array.from($rasterLayers.entries())
			.filter(([_, l]) => l.isActive)
			.map(([layerId, layer]) => {
				const layerDef = findLayerDef(layer.name);
				return {
					id: layerId,
					type: 'raster' as const,
					displayName: layerDef?.display || layer.name,
					subtitle: layerDef?.subtitle || 'Raster Layer',
					onRemove: () => removeRasterEntry(layerId, layer.name)
				} satisfies ActiveLayer;
			})
	] as ActiveLayer[];

	$: sortedPathogens = sortByValField(
		Array.from($pathogens || []),
		(pathogen) => $pathogenLabToVal.get(pathogen)
	);

	$: availableAgeGroups = activePathogen
		? Array.from($ageGroups || []).filter((v) => ($ageGroupCounts.get(v) || 0) > 0)
		: [];

	$: availableSyndromes = lmAgeGroup
		? Array.from($syndromes || []).filter((v) => ($syndromeCounts.get(v) || 0) > 0)
		: [];

	// Whether the user has committed the current selection to the map
	let layerAdded = false;

	// When raster disappears while raster toggle is on, turn it off
	$: if (!hasRaster && rasterToggled) {
		rasterToggled = false;
		if (layerAdded) {
			hideRasterLayers();
		}
	}

	function hideAll() {
		// Hide data points
		dataPointsVisibleStore.set(false);
		applyDataPointsVisibility($mapInstance, false);
		// Directly hide every currently-visible raster layer
		rasterVisualizationEnabled.set(false);
		$autoVisibleRasterLayers.forEach((layerId) => {
			updateRasterLayerVisibility(layerId, false);
			updateRasterLayerIsActive(layerId, false);
		});
	}

	function togglePathogens() {
		pathogensExpanded = !pathogensExpanded;
		if (pathogensExpanded) {
			riskFactorsExpanded = false;
			rfOpenSubcategory = '';
			rfOpenGroup = '';
		}
		// Only abandon the pathogen selection if it was never committed to the
		// map (no "+" click yet) — a layer the user already added should
		// survive collapsing this panel to go look at Risk Factors, etc.
		if (!pathogensExpanded && activePathogen && !layerAdded) {
			clearActivePathogen();
		}
	}

	function toggleRiskFactors() {
		riskFactorsExpanded = !riskFactorsExpanded;
		if (riskFactorsExpanded) {
			pathogensExpanded = false;
			if (activePathogen && !layerAdded) clearActivePathogen();
		} else {
			rfOpenSubcategory = '';
			rfOpenGroup = '';
		}
	}

	// One third-level group open at a time, like the sub-categories above it.
	function toggleRFGroup(group: string) {
		rfOpenGroup = rfOpenGroup === group ? '' : group;
	}

	function toggleRFSubcategory(id: string) {
		rfOpenSubcategory = rfOpenSubcategory === id ? '' : id;
		rfOpenGroup = '';
	}

	function isRFLayerAdded(storeName: string): boolean {
		const layer = Array.from($rasterLayers.values()).find((l) => l.name === storeName);
		return layer?.isVisible ?? false;
	}

	function addRFLayer(storeName: string) {
		const entry = Array.from($rasterLayers.entries()).find(([_, l]) => l.name === storeName);
		if (!entry) return;
		const [layerId] = entry;
		updateRasterLayerIsActive(layerId, true);
		updateRasterLayerVisibility(layerId, true);
	}

	function removeRFLayer(storeName: string) {
		const entry = Array.from($rasterLayers.entries()).find(([_, l]) => l.name === storeName);
		if (!entry) return;
		const [layerId] = entry;
		updateRasterLayerVisibility(layerId, false);
		updateRasterLayerIsActive(layerId, false);
	}

	function clearActivePathogen() {
		hideAll();
		layerAdded = false;
		activePathogen = '';
		lmAgeGroup = '';
		lmSyndrome = '';
		dataPointsToggled = false;
		rasterToggled = false;
		selectedPathogens.set(new Set());
		selectedAgeGroups.set(new Set());
		selectedSyndromes.set(new Set());
		clearFilterCache();
		handleFilterChange();
	}

	// "<" in the Age Group / Syndrome / Display panel: go back one step. A layer
	// already added to the map stays (remove it from Active Layers); an
	// uncommitted selection is abandoned.
	function closePathogenConfig() {
		if (layerAdded) {
			pathogenConfigExpanded = false;
		} else {
			clearActivePathogen();
		}
	}

	async function activatePathogen(pathogen: string) {
		if (activePathogen === pathogen) {
			// Clicking the active pathogen reopens its panel if that's closed.
			// With the panel open, it deselects an uncommitted selection, as
			// before, but leaves a layer that's on the map alone.
			if (!pathogenConfigExpanded) {
				pathogenConfigExpanded = true;
			} else if (!layerAdded) {
				clearActivePathogen();
			}
			return;
		}
		pathogenConfigExpanded = true;
		hideAll();
		layerAdded = false;
		activePathogen = pathogen;
		lmAgeGroup = '';
		lmSyndrome = '';
		dataPointsToggled = false;
		rasterToggled = false;
		lmVisualizationType = 'dots';
		visualizationType.set('dots');
		selectedPathogens.set(new Set([pathogen]));
		selectedAgeGroups.set(new Set());
		selectedSyndromes.set(new Set());
		clearFilterCache();
		await handleFilterChange();
	}

	async function selectAgeGroup(val: string) {
		// Changing age group after adding → require explicit "+" click again
		if (layerAdded) { hideAll(); layerAdded = false; dataPointsToggled = false; rasterToggled = false; }
		lmAgeGroup = val;
		lmSyndrome = '';
		selectedAgeGroups.set(val ? new Set([val]) : new Set());
		selectedSyndromes.set(new Set());
		clearFilterCache();
		await handleFilterChange();
	}

	async function selectSyndrome(val: string) {
		// Changing syndrome after adding → require explicit "+" click again
		if (layerAdded) { hideAll(); layerAdded = false; dataPointsToggled = false; rasterToggled = false; }
		lmSyndrome = val;
		selectedSyndromes.set(val ? new Set([val]) : new Set());
		clearFilterCache();
		await handleFilterChange();
	}

	function showRasterLayers() {
		rasterVisualizationEnabled.set(true);
		$autoVisibleRasterLayers.forEach((layerId) => {
			updateRasterLayerIsActive(layerId, true);
			updateRasterLayerVisibility(layerId, true);
		});
	}

	function hideRasterLayers() {
		rasterVisualizationEnabled.set(false);
		$autoVisibleRasterLayers.forEach((layerId) => {
			updateRasterLayerVisibility(layerId, false);
			updateRasterLayerIsActive(layerId, false);
		});
	}

	// × on a raster entry in Active Layers. The pathogen's own raster also turns off the
	// config panel's Raster toggle (so its +/- resets), like the data-points ×.
	function removeRasterEntry(layerId: string, storeName: string) {
		if ($autoVisibleRasterLayers.has(layerId)) {
			rasterToggled = false;
			hideRasterLayers();
			if (!dataPointsToggled) layerAdded = false;
			clearSelectionIfDone();
		} else {
			removeRFLayer(storeName);
		}
	}

	function toggleDataPoints() {
		const isActive = layerAdded && dataPointsToggled;
		if (isActive) {
			dataPointsToggled = false;
			dataPointsVisibleStore.set(false);
			applyDataPointsVisibility($mapInstance, false);
			if (!rasterToggled) layerAdded = false;
		} else {
			dataPointsToggled = true;
			layerAdded = true;
			dataPointsVisibleStore.set(true);
			applyDataPointsVisibility($mapInstance, true);
		}
	}

	function toggleRaster() {
		if (!hasRaster) return;
		const isActive = layerAdded && rasterToggled;
		if (isActive) {
			rasterToggled = false;
			hideRasterLayers();
			if (!dataPointsToggled) layerAdded = false;
		} else {
			rasterToggled = true;
			layerAdded = true;
			dataPointsVisibleStore.set(dataPointsToggled);
			applyDataPointsVisibility($mapInstance, dataPointsToggled);
			showRasterLayers();
		}
	}

	// After a × in Active Layers: if nothing from the pathogen selection is left on the
	// map and the Pathogens panel is closed, the user is done with it, so reset the
	// selections. With the panel open they're kept, e.g. to swap points for the raster.
	function clearSelectionIfDone() {
		if (!dataPointsToggled && !rasterToggled && !pathogensExpanded && activePathogen) {
			clearActivePathogen();
		}
	}

	// × on the data-points entry in Active Layers: removes only the points. The
	// pathogen's raster, if added, stays on the map and in the list.
	function removeLayer() {
		dataPointsToggled = false;
		if (!rasterToggled) layerAdded = false;
		dataPointsVisibleStore.set(false);
		applyDataPointsVisibility($mapInstance, false);
		expandedLayerDetails.delete('pathogen-layer');
		expandedLayerDetails = expandedLayerDetails;
		clearSelectionIfDone();
	}

	function toggleActiveLayers() {
		activeLayersExpanded = !activeLayersExpanded;
	}

	function toggleLayerDetail(id: string) {
		if (expandedLayerDetails.has(id)) {
			expandedLayerDetails.delete(id);
		} else {
			expandedLayerDetails.add(id);
		}
		expandedLayerDetails = expandedLayerDetails;
	}

	// Split "Prefix E. coli (Abbrev)" onto two lines for readability
	function formatPathogenDisplay(pathogen: string): string {
		const match = pathogen.match(/^(.*?)\s*((?:__)?E\.\s*coli.*)$/s);
		if (match && match[1].trim()) {
			return `${formatDropdownText(match[1].trim())}<br>${formatDropdownText(match[2].trim())}`;
		}
		return formatDropdownText(pathogen);
	}

	const panelBase =
		'flex-shrink-0 rounded-lg border border-white/30 bg-gradient-to-br from-white/85 to-white/70 backdrop-blur-md shadow-lg overflow-hidden';
</script>

<!-- Panels flow left-to-right: leftmost is main, each new panel appears to its right -->
<div class="flex flex-row items-start gap-2">

	<!-- ── Left column: Main Panel stacked above Active Layers Panel ── -->
	<div class="flex flex-col gap-2" bind:this={leftColumnEl}>

	<!-- ── Main Panel (leftmost, always visible) ── -->
	<div class="{panelBase} w-48">
		<!-- Header -->
		<div class="border-b border-white/30 bg-white/40 px-2 py-1.5">
			<div class="flex items-center justify-between">
				<h2 class="text-base-content text-sm font-semibold">Layer Manager</h2>
				<button
					class="btn btn-ghost btn-square btn-xs"
					title={collapsed ? 'Expand' : 'Collapse'}
					onclick={() => (collapsed = !collapsed)}
				>
					<svg xmlns="http://www.w3.org/2000/svg" class="h-3.5 w-3.5" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
						{#if collapsed}
							<polyline points="9 18 15 12 9 6"></polyline>
						{:else}
							<polyline points="15 18 9 12 15 6"></polyline>
						{/if}
					</svg>
				</button>
			</div>
		</div>

		{#if !collapsed}
			<div class="p-2 space-y-1">
				<!-- Pathogens category -->
				<button
					class="flex w-full items-center justify-between rounded-md px-2 py-1.5 text-left text-xs transition-colors {pathogensExpanded
						? 'bg-warning/10 text-amber-800 font-medium'
						: 'hover:bg-white/60 text-base-content'}"
					onclick={togglePathogens}
				>
					<span class="flex items-center gap-2">
						<svg xmlns="http://www.w3.org/2000/svg" class="h-3.5 w-3.5 flex-shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
							<circle cx="12" cy="12" r="3" stroke-width="2" />
							<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M12 1v4M12 19v4M4.22 4.22l2.83 2.83M16.95 16.95l2.83 2.83M1 12h4M19 12h4M4.22 19.78l2.83-2.83M16.95 7.05l2.83-2.83" />
						</svg>
						{pathogenSectionTitle}
					</span>
					<svg xmlns="http://www.w3.org/2000/svg" class="h-3.5 w-3.5 flex-shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
						<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.5" d="M9 5l7 7-7 7" />
					</svg>
				</button>

				<!-- Risk Factors / Interventions -->
				<button
					class="flex w-full items-center justify-between rounded-md px-2 py-1.5 text-left text-xs transition-colors {riskFactorsExpanded
						? 'bg-warning/10 text-amber-800 font-medium'
						: 'hover:bg-white/60 text-base-content'}"
					onclick={toggleRiskFactors}
				>
					<span class="flex items-center gap-2">
						<svg xmlns="http://www.w3.org/2000/svg" class="h-3.5 w-3.5 flex-shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
							<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M3 12l2-2m0 0l7-7 7 7M5 10v10a1 1 0 001 1h3m10-11l2 2m-2-2v10a1 1 0 01-1 1h-3m-6 0a1 1 0 001-1v-4a1 1 0 011-1h2a1 1 0 011 1v4a1 1 0 001 1m-6 0h6" />
						</svg>
						{#if rfSectionTitle.includes(' & ')}
							<span class="leading-tight">
								<span class="block">{rfSectionTitle.split(' & ')[0]} &</span>
								<span class="block">{rfSectionTitle.split(' & ')[1]}</span>
							</span>
						{:else}
							{rfSectionTitle}
						{/if}
					</span>
					<svg xmlns="http://www.w3.org/2000/svg" class="h-3.5 w-3.5 flex-shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
						<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.5" d="M9 5l7 7-7 7" />
					</svg>
				</button>

			</div>
		{/if}
	</div>

	<!-- ── Active Layers Panel (below Main panel) ── -->
	<div class="{panelBase} w-48">
		<!-- Header -->
		<div class="border-b border-white/30 bg-white/40 px-2 py-1.5">
			<div class="flex items-center justify-between">
				<div class="flex items-center gap-2">
					<h2 class="text-base-content text-xs font-semibold">Active Layers</h2>
					{#if activeLayers.length > 0}
						<span class="badge badge-primary badge-xs">{activeLayers.length}</span>
					{/if}
				</div>
				<button
					class="btn btn-ghost btn-square btn-xs"
					title={activeLayersExpanded ? 'Collapse' : 'Expand'}
					onclick={toggleActiveLayers}
				>
					<svg
						xmlns="http://www.w3.org/2000/svg"
						class="h-3.5 w-3.5 flex-shrink-0 transition-transform {activeLayersExpanded ? 'rotate-180' : ''}"
						fill="none" viewBox="0 0 24 24" stroke="currentColor"
					>
						<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.5" d="M19 9l-7 7-7-7" />
					</svg>
				</button>
			</div>
		</div>

		{#if activeLayersExpanded}
			<!-- Scrolls within the space left in the viewport (see fitToViewport); closes the
			     fixed-position color-scale menu on scroll so it doesn't detach from its trigger. -->
			<div
				transition:slide={{ duration: 180 }}
				class="p-2 space-y-1 overflow-y-auto"
				use:fitToViewport={leftColumnEl}
				onscroll={() => (colorScaleOpenFor = null)}
			>
				{#if activeLayers.length === 0}
					<p class="px-3 py-3 text-center text-xs text-base-content/40 italic">No active layers yet</p>
				{:else}
					{#each activeLayers as layer (layer.id)}
						<div class="rounded-md border border-white/50 bg-white/30 overflow-hidden">
							<!-- Layer row header -->
							<div class="flex items-center gap-1 px-2 py-1.5">
								<button
									class="flex flex-1 items-center gap-1.5 text-left min-w-0"
									onclick={() => toggleLayerDetail(layer.id)}
									title="Show layer details"
								>
									<span class="text-xs font-medium leading-tight truncate flex-1">{@html layer.displayName}</span>
									<svg
										xmlns="http://www.w3.org/2000/svg"
										class="h-3 w-3 flex-shrink-0 text-base-content/40 transition-transform {expandedLayerDetails.has(layer.id) ? 'rotate-180' : ''}"
										fill="none" viewBox="0 0 24 24" stroke="currentColor"
									>
										<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.5" d="M19 9l-7 7-7-7" />
									</svg>
								</button>
								<button
									class="btn btn-ghost btn-square flex-shrink-0 text-error/70 hover:text-error hover:bg-error/10"
									style="min-height:0;height:1.4rem;width:1.4rem;padding:0;"
									onclick={layer.onRemove}
									title="Remove layer"
									aria-label="Remove layer"
								>
									<svg xmlns="http://www.w3.org/2000/svg" class="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
										<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.5" d="M6 18L18 6M6 6l12 12" />
									</svg>
								</button>
							</div>

							<!-- Expanded layer details -->
							{#if expandedLayerDetails.has(layer.id)}
								<div transition:slide={{ duration: 150 }} class="border-t border-white/40 bg-white/20 px-2.5 py-2 space-y-2.5">
									<!-- Type + subtitle -->
									<div class="flex items-center gap-1.5 flex-wrap">
										<span class="badge badge-xs {layer.type === 'pathogen' ? 'badge-secondary' : 'badge-warning'} badge-outline">
											{layer.type === 'pathogen' ? 'Point Data' : 'Raster'}
										</span>
									</div>
									<p class="text-[10px] text-base-content/60 leading-snug">{layer.subtitle}</p>

									<!-- Color Scale (raster layers only) -->
									{#if layer.type === 'raster'}
										{@const rLayer = $rasterLayers.get(layer.id)}
										<div>
											<p class="text-[10px] font-semibold text-base-content/70 uppercase tracking-wide mb-1">Colormap</p>
											<div class="flex items-center gap-1.5">
												<button
													type="button"
													class="flex flex-1 items-center gap-1.5 rounded-md border border-base-300 bg-white/80 px-1.5 min-w-0"
													style="height: 1.625rem; min-height: 1.625rem;"
													onclick={(e) => toggleColorScaleDropdown(layer.id, e)}
												>
													<span
														class="h-2.5 w-5 flex-shrink-0 rounded-sm border border-black/10"
														style="background: {getColormapGradientCss(rLayer?.colormap ?? DEFAULT_COLORMAP, rLayer?.colormapReversed)};"
													></span>
													<span class="flex-1 truncate text-[10px] text-left">
														{AVAILABLE_COLORMAPS.find((c) => c.id === (rLayer?.colormap ?? DEFAULT_COLORMAP))?.label ?? 'Paper'}
													</span>
												</button>
												<button
													class="btn px-2 {rLayer?.colormapReversed ? 'btn-secondary' : 'btn-ghost border border-base-300'}"
													style="height: 1.625rem; min-height: 1.625rem;"
													title={rLayer?.colormapReversed ? 'Un-reverse color scale' : 'Reverse color scale'}
													aria-label={rLayer?.colormapReversed ? 'Un-reverse color scale' : 'Reverse color scale'}
													onclick={() => updateRasterLayerColormap(layer.id, { reversed: !rLayer?.colormapReversed })}
												>
													<svg xmlns="http://www.w3.org/2000/svg" class="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="2">
														<path stroke-linecap="round" stroke-linejoin="round" d="M3 7.5 7.5 3m0 0L12 7.5M7.5 3v13.5m13.5 0L16.5 21m0 0L12 16.5m4.5 4.5V7.5" />
													</svg>
												</button>
											</div>
										</div>
									{/if}
								</div>
							{/if}
						</div>
					{/each}
				{/if}
			</div>
		{/if}
	</div>

	</div><!-- end left column -->

	<!-- ── Pathogens Panel (appears to right of Main when Pathogens is expanded) ── -->
	{#if pathogensExpanded && !collapsed}
		<div
			class="{panelBase} w-48"
			transition:fly={{ x: -40, duration: 220, opacity: 0 }}
		>
			<!-- Header -->
			<div class="border-b border-white/30 bg-white/40 px-2 py-1.5">
				<div class="flex items-center gap-2">
					<button
						class="text-base-content/50 hover:text-base-content transition-colors"
						onclick={togglePathogens}
						title="Collapse Pathogens"
					>
						<svg xmlns="http://www.w3.org/2000/svg" class="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
							<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7" />
						</svg>
					</button>
					<h3 class="text-base-content text-xs font-semibold">{pathogenSectionTitle}</h3>
				</div>
			</div>

			<!-- Pathogen list -->
			<div class="max-h-[calc(100vh-280px)] overflow-y-auto py-1">
				{#each sortedPathogens as pathogen}
					{@const isActive = activePathogen === pathogen}
					{@const count = $pathogenCounts.get(pathogen) || 0}
					{@const { level } = parseIndentationPrefix(pathogen)}
					<button
						class="flex w-full items-center justify-between py-1 text-left text-xs transition-colors {isActive
							? 'bg-warning/10 text-amber-800 font-medium'
							: 'hover:bg-white/60 text-base-content'}"
						style="padding-left: {8 + level * 16}px; padding-right: 8px;"
						onclick={() => activatePathogen(pathogen)}
					>
						<span class="flex items-start gap-2">
							<span
								class="mt-1 inline-block h-[7px] w-[7px] flex-shrink-0 rounded-full border-2 {isActive
									? 'border-warning bg-warning'
									: 'border-gray-500 bg-transparent'}"
							></span>
							<span class="leading-snug">{@html formatPathogenDisplay(pathogen)}</span>
						</span>
						<span class="flex items-center gap-1">
							<span class="text-base-content/40 text-xs">{count}</span>
							{#if isActive}
								<svg xmlns="http://www.w3.org/2000/svg" class="text-amber-800 h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor">
									<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2.5" d="M9 5l7 7-7 7" />
								</svg>
							{/if}
						</span>
					</button>
				{/each}
			</div>
		</div>
	{/if}

	<!-- ── Risk Factors Panel (appears to right of Main when Risk Factors is expanded) ── -->
	{#if riskFactorsExpanded && !collapsed}
		<div
			class="{panelBase} w-48"
			transition:fly={{ x: -40, duration: 220, opacity: 0 }}
		>
			<!-- Header -->
			<div class="border-b border-white/30 bg-white/40 px-2 py-1.5">
				<div class="flex items-center gap-2">
					<button
						class="text-base-content/50 hover:text-base-content transition-colors"
						onclick={toggleRiskFactors}
						title="Collapse Risk Factors"
					>
						<svg xmlns="http://www.w3.org/2000/svg" class="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
							<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7" />
						</svg>
					</button>
					<h3 class="text-xs font-semibold leading-tight">
						{#if rfSectionTitle.includes(' & ')}
							<span class="block">{rfSectionTitle.split(' & ')[0]} &</span>
							<span class="block">{rfSectionTitle.split(' & ')[1]}</span>
						{:else}
							{rfSectionTitle}
						{/if}
					</h3>
				</div>
			</div>

			<!-- Sub-categories (vertical accordion) -->
			<div class="max-h-[calc(100vh-280px)] overflow-y-auto pb-4">
				{#each rfSubcategories as sub}
					{@const isOpen = rfOpenSubcategory === sub.id}

					<!-- Sub-category header -->
					<button
						class="flex w-full items-center justify-between pl-4 pr-2 py-1.5 text-left text-xs font-medium transition-colors {isOpen
							? 'bg-warning/10 text-amber-800'
							: 'hover:bg-white/60 text-base-content'}"
						onclick={() => toggleRFSubcategory(sub.id)}
					>
						<span class="flex items-center gap-2">
							<span class="inline-block h-[7px] w-[7px] flex-shrink-0 rounded-full border-2 {isOpen ? 'border-warning bg-warning' : 'border-gray-500 bg-transparent'}"></span>
							{sub.label}
						</span>
						<svg
							xmlns="http://www.w3.org/2000/svg"
							class="h-3.5 w-3.5 flex-shrink-0 transition-transform {isOpen ? 'rotate-180' : ''}"
							fill="none" viewBox="0 0 24 24" stroke="currentColor"
						>
							<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7" />
						</svg>
					</button>

					<!-- Layer list (expands downward) -->
					{#if isOpen && sub.layers.length > 0}
						<div class="border-warning/20 bg-warning/5 divide-white/40 divide-y border-t">
							{#each sub.layers as layer, i}
								{@const added = isRFLayerAdded(layer.storeName)}
								{#if layer.group && layer.group !== sub.layers[i - 1]?.group}
									{@const groupOpen = rfOpenGroup === layer.group}
									{@const g = guideStyles(GUIDE_X1, layer.topFirst, layer.topLast, GUIDE_LEAD_SUB)}
									<button
										class="relative flex w-full items-center justify-between py-1.5 pr-2 text-left text-[10px] font-semibold uppercase tracking-wide transition-colors {groupOpen
											? 'text-amber-800'
											: 'text-base-content/70 hover:bg-white/60'}"
										style="padding-left: {GUIDE_CHILD_PAD}px"
										onclick={() => toggleRFGroup(layer.group ?? '')}
									>
										{#if !rfOpenGroup}
											<span aria-hidden="true" class="pointer-events-none absolute border-l border-gray-400" style={g.vertical}></span>
											<span aria-hidden="true" class="pointer-events-none absolute border-t border-gray-400" style={g.tick}></span>
										{/if}
										<span>{layer.group}</span>
										<svg
											xmlns="http://www.w3.org/2000/svg"
											class="h-3 w-3 flex-shrink-0 transition-transform {groupOpen ? 'rotate-180' : ''}"
											fill="none" viewBox="0 0 24 24" stroke="currentColor"
										>
											<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 9l-7 7-7-7" />
										</svg>
									</button>
								{/if}
								{#if !layer.group || rfOpenGroup === layer.group}
								{@const g = layer.group
									? guideStyles(GUIDE_X2, layer.groupFirst, layer.groupLast, GUIDE_LEAD_GROUP)
									: guideStyles(GUIDE_X1, layer.topFirst, layer.topLast, GUIDE_LEAD_SUB)}
								<div
									class="relative flex items-center justify-between gap-1.5 py-1 pr-2"
									style="padding-left: {layer.group ? GUIDE_ITEM_PAD : GUIDE_CHILD_PAD}px"
								>
									{#if layer.group || !rfOpenGroup}
										<span aria-hidden="true" class="pointer-events-none absolute border-l border-gray-400" style={g.vertical}></span>
										<span aria-hidden="true" class="pointer-events-none absolute border-t border-gray-400" style={g.tick}></span>
									{/if}
									<div class="flex flex-col">
										<span class="text-base-content text-xs font-medium">{layer.display}</span>
										{#if layer.description}<span class="text-base-content/50 text-[10px] italic">{layer.description}</span>{/if}
									</div>
									<button
										class="flex h-5 w-5 flex-shrink-0 items-center justify-center rounded-full text-white transition-colors {added ? 'bg-error/80 hover:bg-error' : 'bg-secondary/80 hover:bg-secondary'}"
										onclick={() => added ? removeRFLayer(layer.storeName) : addRFLayer(layer.storeName)}
										title={added ? 'Remove layer' : 'Add layer'}
									>
										<svg xmlns="http://www.w3.org/2000/svg" class="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="3">
											{#if added}
												<path stroke-linecap="round" stroke-linejoin="round" d="M20 12H4" />
											{:else}
												<path stroke-linecap="round" stroke-linejoin="round" d="M12 4v16m8-8H4" />
											{/if}
										</svg>
									</button>
								</div>
								{/if}
							{/each}
						</div>
					{/if}
				{/each}
			</div>
		</div>
	{/if}

	<!-- ── Config Panel (appears to right of Pathogens when a pathogen is active) ── -->
	{#if activePathogen && pathogensExpanded && pathogenConfigExpanded && !collapsed}
		<div
			class="{panelBase} w-48"
			transition:fly={{ x: -40, duration: 220, opacity: 0 }}
		>
			<!-- Header -->
			<div class="border-b border-white/30 bg-white/40 px-2 py-1.5">
				<div class="flex items-center gap-2">
					<button
						class="text-base-content/50 hover:text-base-content transition-colors"
						onclick={closePathogenConfig}
						title="Back to pathogen list"
					>
						<svg xmlns="http://www.w3.org/2000/svg" class="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
							<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7" />
						</svg>
					</button>
					<h3 class="text-xs font-semibold leading-snug">
						{@html formatPathogenDisplay(activePathogen)}
					</h3>
				</div>
			</div>

			<!-- Controls group -->
			<div class="max-h-[calc(100vh-280px)] space-y-2 overflow-y-auto p-2.5">

				<!-- Age Group -->
				<div>
					<label class="text-base-content/60 mb-1 block text-xs font-medium uppercase tracking-wide" for="lm-agegroup">
						Age Group
					</label>
					<select
						id="lm-agegroup"
						class="select select-sm select-bordered w-full bg-white/80 text-xs focus:border-primary"
						value={lmAgeGroup}
						onchange={(e) => selectAgeGroup(e.currentTarget.value)}
					>
						<option value="">Select age group</option>
						{#each availableAgeGroups as val}
							{@const { level, text: ageLabel } = parseIndentationPrefix($ageGroupValToLab.get(val) || val)}
							<option value={val}>{'    '.repeat(level) + ageLabel}</option>
						{/each}
					</select>
				</div>

				<!-- Syndrome -->
				<div>
					<label
						class="text-base-content/60 mb-1 block text-xs font-medium uppercase tracking-wide"
						for="lm-syndrome"
					>
						Syndrome
					</label>
					<select
						id="lm-syndrome"
						class="select select-sm select-bordered w-full bg-white/80 text-xs focus:border-primary disabled:opacity-40"
						value={lmSyndrome}
						disabled={!lmAgeGroup}
						onchange={(e) => selectSyndrome(e.currentTarget.value)}
					>
						<option value="">
							{lmAgeGroup ? 'Select syndrome' : 'Select age group first'}
						</option>
						{#each availableSyndromes as val}
							{@const { level, text: synLabel } = parseIndentationPrefix($syndromeValToLab.get(val) || val)}
							<option value={val}>{'    '.repeat(level) + synLabel}</option>
						{/each}
					</select>
				</div>

				<!-- Display (grayed out until a syndrome is selected -- guides the user
				     through Age Group -> Syndrome -> Display in order) -->
				<div>
					<p class="text-primary mb-1 text-xs font-medium uppercase tracking-wide">
						Display
					</p>
					<div class="space-y-1.5">
						<!-- Data Points row (grayed out until a syndrome is selected) -->
						<div class="border-base-300 rounded-md border px-2.5 py-1.5 {lmSyndrome ? 'bg-white/50' : 'opacity-40'}">
							<div class="flex items-center justify-between">
								<span class="flex items-center gap-1.5 text-xs">
									<svg xmlns="http://www.w3.org/2000/svg" class="h-3 w-3 flex-shrink-0" fill="currentColor" viewBox="0 0 24 24">
										<circle cx="5" cy="12" r="2" /><circle cx="12" cy="5" r="2" />
										<circle cx="19" cy="12" r="2" /><circle cx="12" cy="19" r="2" />
										<circle cx="12" cy="12" r="2" />
									</svg>
									Data Points
								</span>
								<button
									class="flex h-5 w-5 items-center justify-center rounded-full text-white transition-colors {layerAdded && dataPointsToggled ? 'bg-error/80 hover:bg-error' : lmSyndrome ? 'bg-secondary/80 hover:bg-secondary' : 'cursor-not-allowed bg-base-300'}"
									onclick={toggleDataPoints}
									disabled={!lmSyndrome}
									title={!lmSyndrome ? 'Select a syndrome first' : layerAdded && dataPointsToggled ? 'Remove data points' : 'Add data points'}
								>
									<svg xmlns="http://www.w3.org/2000/svg" class="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="3">
										{#if layerAdded && dataPointsToggled}
											<path stroke-linecap="round" stroke-linejoin="round" d="M20 12H4" />
										{:else}
											<path stroke-linecap="round" stroke-linejoin="round" d="M12 4v16m8-8H4" />
										{/if}
									</svg>
								</button>
							</div>
						</div>
						<!-- Raster Layer row (grayed out until a syndrome is selected, and
						     stays grayed out if this combination has no raster) -->
						<div class="border-base-300 flex items-center justify-between rounded-md border px-2.5 py-1.5 {hasRaster && lmSyndrome ? 'bg-white/50' : 'opacity-40'}">
							<span class="flex items-center gap-1.5 text-xs">
								<svg xmlns="http://www.w3.org/2000/svg" class="h-3 w-3 flex-shrink-0" fill="none" viewBox="0 0 24 24" stroke="currentColor">
									<path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 20l-5.447-2.724A1 1 0 013 16.382V5.618a1 1 0 011.447-.894L9 7m0 13l6-3m-6 3V7m6 10l4.553 2.276A1 1 0 0021 18.382V7.618a1 1 0 00-.553-.894L15 4m0 13V4m0 0L9 7" />
								</svg>
								Raster Layer
							</span>
							<button
								class="flex h-5 w-5 items-center justify-center rounded-full text-white transition-colors {layerAdded && rasterToggled ? 'bg-error/80 hover:bg-error' : hasRaster && lmSyndrome ? 'bg-secondary/80 hover:bg-secondary' : 'cursor-not-allowed bg-base-300'}"
								onclick={toggleRaster}
								disabled={!hasRaster || !lmSyndrome}
								title={!lmSyndrome ? 'Select a syndrome first' : !hasRaster ? 'No raster available' : layerAdded && rasterToggled ? 'Remove raster layer' : 'Add raster layer'}
							>
								<svg xmlns="http://www.w3.org/2000/svg" class="h-3 w-3" fill="none" viewBox="0 0 24 24" stroke="currentColor" stroke-width="3">
									{#if layerAdded && rasterToggled}
										<path stroke-linecap="round" stroke-linejoin="round" d="M20 12H4" />
									{:else}
										<path stroke-linecap="round" stroke-linejoin="round" d="M12 4v16m8-8H4" />
									{/if}
								</svg>
							</button>
						</div>
					</div>
				</div>

			</div>
		</div>
	{/if}

	<!-- Color scale floating menu: rendered as a sibling here (outside the
	     backdrop-blur/overflow-hidden panels above) and fixed-positioned next
	     to whichever trigger opened it, so it isn't clipped or trapped by them. -->
	{#if colorScaleOpenFor}
		{@const openLayer = $rasterLayers.get(colorScaleOpenFor)}
		<ul
			bind:this={colorScaleMenuEl}
			class="menu z-[9999] flex-nowrap overflow-y-auto rounded-md border border-base-300 bg-white/95 p-1 shadow-lg"
			style="position: fixed; {colorScalePos.top !== undefined ? `top: ${colorScalePos.top}px;` : `bottom: ${colorScalePos.bottom}px;`} left: {colorScalePos.left}px; width: {colorScalePos.width}px; max-height: {colorScalePos.maxHeight}px;"
		>
			{#each AVAILABLE_COLORMAPS as cm, i}
				{#if cm.diverging && !AVAILABLE_COLORMAPS[i - 1]?.diverging}
					<li class="menu-title mt-1 border-t border-base-300 px-1.5 pb-0.5 pt-1.5 text-[10px] uppercase tracking-wide">
						Diverging
					</li>
				{/if}
				<li>
					<button
						class="flex items-center gap-1.5 rounded px-1.5 py-1 {((openLayer?.colormap ?? DEFAULT_COLORMAP) === cm.id) ? 'bg-primary/10 font-medium' : ''}"
						onclick={() => {
							updateRasterLayerColormap(colorScaleOpenFor as string, { colormap: cm.id });
							colorScaleOpenFor = null;
						}}
					>
						<span
							class="h-2.5 w-5 flex-shrink-0 rounded-sm border border-black/10"
							style="background: {getColormapGradientCss(cm.id, openLayer?.colormapReversed)};"
						></span>
						<span class="text-[10px]">{cm.label}</span>
					</button>
				</li>
			{/each}
		</ul>
	{/if}

</div>
