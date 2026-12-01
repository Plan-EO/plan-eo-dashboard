<script lang="ts">
	import { onMount, onDestroy } from 'svelte';
	import type { Map as MaplibreMap } from 'maplibre-gl';
	import 'maplibre-gl/dist/maplibre-gl.css';
	import { getStyleById } from './MapStyles';
	import { selectedMapStyle } from '$lib/stores/mapStyle.store';
	import {
		loadPointsData,
		isLoading,
		loadingMessage,
		dataError,
		skippedRowsCount,
		pointsData,
		filteredPointsData,
		rasterLayers,
		updateAllRasterLayersOpacity,
		pathogens,
		ageGroups,
		syndromes,
		selectedPathogens,
		selectedAgeGroups,
		selectedSyndromes,
		ageGroupValToLab,
		syndromeValToLab,
		clearFilterCache,
		pointsAddedToMap
	} from './store';
	import { parseUrlFilters, serializeFiltersToUrl, debounce } from './utils/urlParams';
	import { processPathogenData } from './utils/csvDataProcessor';
	import { isClickOnVisibleRaster } from './utils/rasterClickUtils';
	import { preloadData, addHomeButton } from './utils/MapInitializer';
	import { clearSpiderfy, LEAVES_LAYER_ID } from './utils/spiderfy';
	import {
		getRasterValueAtCoordinate,
		getRasterValueAtCoordinateFast,
		findVisibleRasterLayerAtCoordinate,
		isLatitudeInWebMercatorRange
	} from './utils/rasterPixelQuery';
	import { WEB_MERCATOR_MAX_LATITUDE } from './utils/geoTiffProcessor';
	import { readRasterValueAt } from './utils/geoTiffProcessor';

	// Import modularized components
	import MapCore from './components/MapCore.svelte';
	import MapControls from './components/MapControls.svelte';
	import RasterLayerManager from './components/RasterLayerManager.svelte';
	import MapLayer from './components/MapLayer.svelte';
	import LayerManager from './components/LayerManager.svelte';
	import MapPopover from './components/MapPopover.svelte';
	// import MapLegend from './components/MapLegend.svelte'; // disabled -- see commented-out usage below
	import MultiPointPopover from './components/MultiPointPopover.svelte';
	import RasterLegend from './components/RasterLegend.svelte';
	import RasterDataOverlay from './components/RasterDataOverlay.svelte';
	import type { VisualizationType } from './store';
	import type { RasterLayer } from '$lib/types';
	import { detectOverlappingFeatures } from './utils/overlapDetection';

	// Props that can be passed to the component
	// Previous default (whole-world view), kept here in case we need to revert:
	// initialCenter = [-25, 16], initialZoom = 1.2
	// Kept separate from initialCenter/initialZoom, which a shared URL can
	// override on load, so the home button always returns to the true default.
	const DEFAULT_CENTER: [number, number] = [7, 5.163677201297574]; // [lng, lat]
	const DEFAULT_ZOOM = 2.0;
	export let initialCenter: [number, number] = DEFAULT_CENTER; // Default center coordinates [lng, lat]
	export let initialZoom: number = DEFAULT_ZOOM; // Default zoom level
	export let initialStyleId: string | null = null; // Optional style ID to use

	// Track the global opacity value for raster layers
	let globalOpacity = 80; // Default to 80%

	// Map instance and state
	let map: MaplibreMap | null = null;
	let isStyleLoaded = false;

	// Debug overlay state
	let showRasterDataOverlay = false; // Hide red pixels by default

	// References to child components
	let rasterLayerManager: RasterLayerManager;

	// Popover state
	let showPopover = false;
	let popoverCoordinates: [number, number] | null = null;
	let popoverProperties: any = null;

	// Raster tab of a single study's popup: the raster popup's properties at the
	// study's location, fetched after the popup opens. rasterTabRequest discards a
	// result that arrives after the popup was closed or replaced.
	let rasterTabProperties: any = null;
	let rasterTabLoading = false;
	let rasterTabRequest = 0;
	// Final prevalence label (with CI) for an empty-map raster popup, which opens with
	// the value alone; MapPopover applies it in place instead of rebuilding the popup.
	let popoverCILabel: string | null = null;

	// Multi-point popover state
	let showMultiPointPopover = false;
	let multiPointFeatures: maplibregl.MapGeoJSONFeature[] = [];

	// Dismissible warning when the last data load dropped rows for missing/
	// invalid coordinates. Re-arms itself if a later load has a different count.
	let skippedRowsWarningDismissed = false;
	let lastSkippedRowsCount = 0;
	$: if ($skippedRowsCount !== lastSkippedRowsCount) {
		lastSkippedRowsCount = $skippedRowsCount;
		skippedRowsWarningDismissed = false;
	}

	// Debug state
	let debugInfo = {
		lastClick: null as [number, number] | null,
		pixelCoords: null as { x: number; y: number } | null,
		rasterValue: null as number | null,
		error: null as string | null,
		rasterClicked: false,
		rasterName: null as string | null,
		// Hover state
		hoverCoords: null as [number, number] | null,
		hoverRasterValue: null as number | null,
		hoverRasterName: null as string | null,
		hoverInRaster: false,
		hoverMousePos: null as { x: number; y: number } | null
	};

	// Handle cursor change immediately (no debounce)
	function handleCursorChange(event: maplibregl.MapMouseEvent) {
		if (!map) return;

		const coords: [number, number] = [event.lngLat.lng, event.lngLat.lat];
		const currentRasterLayers = $rasterLayers;

		// 1) Check raster under cursor
		const visibleRasterLayer = findVisibleRasterLayerAtCoordinate(
			currentRasterLayers,
			coords[0],
			coords[1]
		);

		let pointer = false;
		if (visibleRasterLayer) {
			// Only show pointer if there is valid raster data at the coordinate
			const v = getRasterValueAtCoordinateFast(visibleRasterLayer, coords[0], coords[1]);
			pointer = v !== null && isFinite(v as number);
		} else {
			// 2) Check interactive vector layers (points, pies)
			const layersToCheck: string[] = [];
			if (map.getLayer('points-layer')) layersToCheck.push('points-layer');
			if (map.getLayer('pie-charts')) layersToCheck.push('pie-charts');

			if (layersToCheck.length) {
				const featuresAtPoint = map.queryRenderedFeatures([event.point.x, event.point.y], {
					layers: layersToCheck
				});
				pointer = featuresAtPoint.length > 0;
			}
		}

		// 3) Apply cursor style
		map.getCanvas().style.cursor = pointer ? 'pointer' : '';
	}

	// Handle map hover for raster feedback - fast version for tooltip
	function handleMapHoverFast(event: maplibregl.MapMouseEvent) {
		if (!map) return;

		const coords: [number, number] = [event.lngLat.lng, event.lngLat.lat];
		const currentRasterLayers = $rasterLayers;
		debugInfo.hoverMousePos = event.point;

		// Quick check if hovering over a raster
		const visibleRasterLayer = findVisibleRasterLayerAtCoordinate(
			currentRasterLayers,
			coords[0],
			coords[1]
		);

		if (visibleRasterLayer) {
			// Get the raster value using fast version (no neighbor analysis)
			const value = getRasterValueAtCoordinateFast(visibleRasterLayer, coords[0], coords[1]);

			const hoverRescaleMax = visibleRasterLayer.rescale?.[1];
			const hoverScaleFactor = hoverRescaleMax !== undefined && hoverRescaleMax <= 1 ? 100 : 1;

			// Update only essential hover info for tooltip
			debugInfo.hoverInRaster = true;
			debugInfo.hoverRasterValue = value !== null ? value * hoverScaleFactor : null;
		} else {
			debugInfo.hoverInRaster = false;
			debugInfo.hoverRasterValue = null;
		}
	}

	// Slower update for debug panel details
	function handleMapHoverDebug(event: maplibregl.MapMouseEvent) {
		if (!map) return;

		const coords: [number, number] = [event.lngLat.lng, event.lngLat.lat];
		const currentRasterLayers = $rasterLayers;
		debugInfo.hoverCoords = coords;

		const visibleRasterLayer = findVisibleRasterLayerAtCoordinate(
			currentRasterLayers,
			coords[0],
			coords[1]
		);

		if (visibleRasterLayer) {
			debugInfo.hoverRasterName = visibleRasterLayer.name;
		} else {
			debugInfo.hoverRasterName = null;
		}
	}

	// Very light debounce for tooltip (10ms)
	const debouncedHoverFast = debounce(handleMapHoverFast, 10);
	// Heavier debounce for debug panel (100ms)
	const debouncedHoverDebug = debounce(handleMapHoverDebug, 100);

	// Handle map ready event
	function handleMapReady(event: CustomEvent<{ map: MaplibreMap }>) {
		map = event.detail.map;
		isStyleLoaded = true;

		// Add hover event listeners
		map.on('mousemove', handleCursorChange); // Immediate cursor change
		map.on('mousemove', debouncedHoverFast); // Fast tooltip update (10ms)
		map.on('mousemove', debouncedHoverDebug); // Slower debug panel update (100ms)

		// A point/cluster popover's contents (esp. the study list for a cluster) are
		// only valid at the zoom level they were opened at, so close it as soon as
		// the zoom starts changing rather than let it show stale data.
		map.on('zoomstart', closePointPopovers);

		addHomeButton(map, resetMapView);

		// Load data immediately when map is ready
		// DISABLED: Data is already loaded by preloadData in MapInitializer
		// clearFilterCache();
		// loadPointsData(pointDataUrl, true).then(() => {
		// 	// Data loaded successfully
		// 	console.log('Initial data loaded');
		// });

		if (map && !map.getSource('country-boundaries')) {
			map.addSource('country-boundaries', {
				type: 'geojson',
				data: '/ne_110m_admin_0_boundary_lines_land.geojson'
			});

			map.addLayer({
				id: 'country-boundaries-layer',
				type: 'line',
				source: 'country-boundaries',
				layout: {
					visibility: 'none'
				},
				paint: {
					'line-color': '#80808090',
					'line-width': 2
				}
			});

			// Layer ordering will be handled by reactive statements when data is ready
		}
	}

	// Handle style change event
	function handleStyleChange() {
		isStyleLoaded = true;
		if (map) {
			// Use idle event to ensure map is ready for URL serialization
			map.once('idle', () => {
				serializeFiltersToUrl(map, globalOpacity);
			});
		}
	}

	// Handle map click event
	async function handleMapClick(event: CustomEvent) {
		if (!map) return;

		showPopover = false;
		popoverCoordinates = null;
		popoverProperties = null;
		resetRasterTab();

		// Clicks on a dot, a cluster or a fanned-out (spiderfied) dot are handled by
		// MapLayer's handlers via the pointclick event (handlePointClick); a dot's popup
		// does its own raster lookup for its Raster tab. So skip the empty-map raster
		// popup here, or it would compete with (or flash before) theirs.
		const dotLayers = ['points-layer', 'clusters', LEAVES_LAYER_ID].filter((id) => map!.getLayer(id));
		let features: maplibregl.MapGeoJSONFeature[] = [];
		if (dotLayers.length > 0) {
			// Define a small bounding box around the click point to make selection more robust
			const pointClickPixelBuffer = 5; // 5px buffer
			const bbox: [maplibregl.PointLike, maplibregl.PointLike] = [
				[
					event.detail.point.x - pointClickPixelBuffer,
					event.detail.point.y - pointClickPixelBuffer
				],
				[event.detail.point.x + pointClickPixelBuffer, event.detail.point.y + pointClickPixelBuffer]
			];
			features = map.queryRenderedFeatures(bbox, {
				layers: dotLayers
			});
		}

		if (features.length > 0) {
			return;
		}

		const allFeatures = map.queryRenderedFeatures([event.detail.point.x, event.detail.point.y]);
		const isWater = allFeatures.some((feature) => {
			const layerId = feature.layer.id.toLowerCase();
			const sourceLayer = feature.sourceLayer?.toLowerCase() || '';
			return (
				layerId.includes('water') ||
				layerId.includes('ocean') ||
				layerId.includes('sea') ||
				layerId.includes('lake') ||
				layerId.includes('river') ||
				sourceLayer.includes('water') ||
				sourceLayer.includes('ocean') ||
				sourceLayer.includes('sea') ||
				sourceLayer.includes('lake') ||
				sourceLayer.includes('river')
			);
		});

		if (isWater) {
			isLoading.set(false);
			return;
		}

		const clickCoordinates: [number, number] = [event.detail.lngLat.lng, event.detail.lngLat.lat];
		debugInfo.pixelCoords = event.detail.point;

		// Open with the value as soon as it's read; the CI (from the _SE raster, slow on its
		// first load) arrives separately and MapPopover updates the label in place.
		const request = rasterTabRequest;
		const rasterProps = await buildRasterPopupProps(clickCoordinates, {
			showLoading: true,
			onDeferredCI: (label) => {
				if (request === rasterTabRequest) popoverCILabel = label;
			}
		});
		if (request !== rasterTabRequest) return; // another click or a close happened meanwhile
		if (rasterProps) {
			popoverProperties = rasterProps;
			popoverCoordinates = clickCoordinates;
			showPopover = true;
		}
	}

	// Builds the raster popup's properties for the top visible raster at `clickCoordinates`
	// (value, 95% CI from the matching _SE raster, and the layer's metadata text), or
	// returns null if no visible raster covers that spot or it has no data there (e.g.
	// water). Used for empty-map clicks and for a study popup's Raster tab. `showLoading`
	// turns on the global loading indicator once a raster is found (empty-map clicks only).
	// `onDeferredCI`: return without waiting for the CI; it's passed the final prevalence
	// label (with CI if available) when ready.
	async function buildRasterPopupProps(
		clickCoordinates: [number, number],
		{
			showLoading = false,
			onDeferredCI
		}: { showLoading?: boolean; onDeferredCI?: (label: string) => void } = {}
	): Promise<any | null> {
		const currentRasterLayers = $rasterLayers;

		// Check if any raster layer is visible
		const hasVisibleRasterLayer = Array.from(currentRasterLayers.values()).some(
			(layer) => layer.isVisible
		);

		if (!hasVisibleRasterLayer) {
			// No raster layers are visible
			return null;
		}

		console.log(
			'Available raster layers:',
			Array.from(currentRasterLayers.entries()).map(([id, layer]) => ({
				id,
				name: layer.name,
				bounds: layer.bounds,
				visible: layer.isVisible
			}))
		);

		// Debug: Log exact click coordinates and update debug info
		console.log(`Map click at coordinates: lng=${clickCoordinates[0]}, lat=${clickCoordinates[1]}`);
		debugInfo.lastClick = clickCoordinates;
		debugInfo.error = null;
		debugInfo.rasterValue = null;
		debugInfo.rasterClicked = false;
		debugInfo.rasterName = null;

		// Find the visible raster layer at this coordinate
		console.log('Checking for raster at coordinates:', clickCoordinates);
		const visibleRasterLayer = findVisibleRasterLayerAtCoordinate(
			currentRasterLayers,
			clickCoordinates[0],
			clickCoordinates[1]
		);
		console.log('Found visible raster layer:', visibleRasterLayer);

		// If no raster layer found at this coordinate, don't show popover
		if (!visibleRasterLayer) {
			console.log('No raster layer at click location - not showing popover');
			debugInfo.error = 'Click outside raster bounds';
			debugInfo.rasterClicked = false;
			return null; // No raster popover for clicks outside raster
		}

		if (showLoading) isLoading.set(true);
		try {
			// Update debug info to show raster was clicked
			debugInfo.rasterClicked = true;
			debugInfo.rasterName = visibleRasterLayer.name;

			// Debug: Log the raster layer details
			console.log('=== RASTER CLICK DEBUG ===');
			console.log('Click coordinates:', clickCoordinates);
			console.log('Raster layer:', {
				name: visibleRasterLayer.name,
				bounds: visibleRasterLayer.bounds,
				width: visibleRasterLayer.width,
				height: visibleRasterLayer.height,
				hasData: !!visibleRasterLayer.rasterData
			});

			// Get the actual raster value at this coordinate
			const rasterValue = getRasterValueAtCoordinate(
				visibleRasterLayer,
				clickCoordinates[0],
				clickCoordinates[1]
			);

			console.log('Raster value returned:', rasterValue);
			debugInfo.rasterValue = rasterValue;

			if (rasterValue === null) {
				// No data at this location (e.g., ocean)
				console.log('No raster value at this location - stopping');
				debugInfo.error = 'No raster value (likely ocean or no-data area)';
				debugInfo.rasterClicked = true; // We clicked on the raster layer bounds, but no data
				debugInfo.rasterName = visibleRasterLayer.name;
				return null;
			}

			// Infer pathogen and age group from the layer name
			let pathogen = '';
			let ageGroup = '';
			let syndrome = '';

			const layerName = visibleRasterLayer.name;
			const parts = layerName.split(' ');

			// Parse pathogen from layer name (e.g., "SHIG 0-11 Asym Pr")
			if (parts.length > 0) {
				switch (parts[0].toUpperCase()) {
					case 'SHIG':
						pathogen = 'Shigella';
						break;
					case 'ROTA':
						pathogen = 'Rotavirus';
						break;
					case 'NORO':
						pathogen = 'Norovirus';
						break;
					case 'CAMP':
						pathogen = 'Campylobacter';
						break;
					default:
						pathogen = parts[0];
				}
			}

			// Parse age group from layer name (e.g., "0-11" -> "0-11 months")
			if (parts.length > 1) {
				const ageRangePart = parts[1];
				if (ageRangePart === '0-11') {
					ageGroup = '0-11 months';
				} else if (ageRangePart === '12-23') {
					ageGroup = '12-23 months';
				} else if (ageRangePart === '24-59') {
					ageGroup = '24-59 months';
				} else {
					ageGroup = ageRangePart;
				}
			}

			// Parse syndrome type from layer name (e.g., "Asym", "Comm", "Medi")
			if (parts.length > 2) {
				const syndromePart = parts[2];
				switch (syndromePart) {
					case 'Asym':
						syndrome = 'Asymptomatic';
						break;
					case 'Comm':
						syndrome = 'Community';
						break;
					case 'Medi':
						syndrome = 'Medical';
						break;
					default:
						syndrome = 'Diarrhea';
				}
			}

			const formattedLng = clickCoordinates[0].toFixed(4);
			const formattedLat = clickCoordinates[1].toFixed(4);

			// Detect value scale: files on 0-1 proportion scale have rescale max <= 1;
			// files already on 0-100 percentage scale have rescale max > 1.
			// Multiply 0-1 files by 100 so all display values are on the 0-100 scale.
			const rescaleMax = visibleRasterLayer.rescale?.[1];
			const isProportionScale = rescaleMax !== undefined && rescaleMax <= 1;
			const scaleFactor = isProportionScale ? 100 : 1;

			const prevalencePercent = rasterValue * scaleFactor;

			// 95% CI from the matching SE raster, if there is one. Loading that raster can
			// take seconds the first time (then it's cached), so a caller can pass
			// onDeferredCI to get the popup at once with the value alone and the full
			// label once the CI is ready.
			const computeCILabel = async (): Promise<string | null> => {
			try {
				// Derive SE URL by replacing _Pr.tif with _SE.tif
				const seUrl = visibleRasterLayer.sourceUrl.replace('_Pr.tif', '_SE.tif');
				if (seUrl !== visibleRasterLayer.sourceUrl) {
					// Read just the one SE pixel at the click location (a few KB via range
					// requests, instead of downloading and decoding the whole SE raster). It
					// samples the same source pixel the old full-raster lookup did.
					const seRaw = await readRasterValueAt(seUrl, clickCoordinates[0], clickCoordinates[1]);
					// Same 2-decimal rounding getRasterValueAtCoordinate applies, so results
					// are unchanged.
					const seValue = seRaw === null ? null : Math.round(seRaw * 100) / 100;
					if (seValue !== null && isFinite(seValue)) {
						const halfWidth = 1.96 * seValue * scaleFactor;
						const lower = Math.max(0, prevalencePercent - halfWidth);
						const upper = Math.min(100, prevalencePercent + halfWidth);
						return `${prevalencePercent.toFixed(2)} (${lower.toFixed(2)}–${upper.toFixed(2)})`;
					}
				}
			} catch (ciErr) {
				console.warn('Could not compute CI from SE raster:', ciErr);
			}
			return null;
			};

			let prevalenceLabel: string | null = null;
			if (onDeferredCI) {
				const valueOnly = prevalencePercent.toFixed(2);
				prevalenceLabel = `${valueOnly} (interval loading…)`;
				computeCILabel().then((label) => onDeferredCI(label ?? valueOnly));
			} else {
				prevalenceLabel = await computeCILabel();
			}

			// Get metadata for this layer if available
			const metadata = visibleRasterLayer.layerMetadata;
			
			// Determine the heading and subheading based on metadata
			let heading = `${pathogen} Prevalence`;
			let subheading = 'Raster layer data';
			let studySource = 'Raster Layer';
			let studyLink = '#';
			let duration = '-';
			let design = 'Geospatial model';
			
			if (metadata) {
				// Use metadata to populate fields
				if (metadata.type === 'Pathogen') {
					heading = metadata.popupHeading || metadata.study || `${pathogen} Prevalence`;
					subheading = metadata.popupSubheading || metadata.definition || 'Predicted prevalence';
				} else if (metadata.type === 'Risk Factor') {
					heading = metadata.popupHeading || metadata.study || `${metadata.variableName} Coverage`;
					subheading = metadata.popupSubheading || metadata.definition || 'Predicted coverage';
					// For risk factors, show the currently selected pathogen from the
					// user's filter selection rather than the layer's variable name.
					pathogen = Array.from($selectedPathogens)[0] || 'None Selected';
					// Use the selected age group label, falling back to 'None Selected'.
					const selectedAgeVal = Array.from($selectedAgeGroups)[0];
					ageGroup = selectedAgeVal
						? ($ageGroupValToLab.get(selectedAgeVal) || selectedAgeVal)
						: 'None Selected';
					// Use the selected syndrome label, falling back to 'None Selected'.
					const selectedSynVal = Array.from($selectedSyndromes)[0];
					syndrome = selectedSynVal
						? ($syndromeValToLab.get(selectedSynVal) || selectedSynVal)
						: 'None Selected';
				}
				
				// Use metadata for source and link
				studySource = metadata.source || 'Raster Layer';
				studyLink = metadata.hyperlink || '#';
				duration = metadata.period || '-';
				
				// Update syndrome if available in metadata
				if (metadata.syndrome) {
					syndrome = metadata.syndrome;
				}
				
				// Update age group if available in metadata
				if (metadata.ageGroup) {
					ageGroup = metadata.ageGroup;
				}
			}

			// Create properties that match the expected structure for MapPopover
			return {
				// Required fields for popup display
				heading: heading,
				subheading: subheading,
				pathogen: pathogen,
				prevalenceValue: prevalencePercent / 100, // Decimal for color scale
				// Label for display (with CI if available); numbers without % (unit in label)
				prevalence: prevalenceLabel || `${prevalencePercent.toFixed(2)}`,
				ageGroup: ageGroup || 'All ages',
				ageRange: ageGroup || 'All ages',
				syndrome: syndrome || (metadata?.type === 'Risk Factor' ? 'N/A' : 'Diarrhea'),
				location: `${formattedLat}°, ${formattedLng}°`,

				// Additional fields with real metadata
				duration: duration,
				design: design,
				source: studySource,
				hyperlink: studyLink,
				footnote: metadata
					? `${metadata.indicator || 'Value'} from "${layerName}" at ${formattedLng}°, ${formattedLat}°.`
					: `Exact prevalence value from raster layer "${layerName}" at coordinates ${formattedLng}°, ${formattedLat}°.`,
				footnoteDetail: metadata?.footnoteDetail || '',
				layerType: metadata?.type,
				rescaleMin: (visibleRasterLayer.rescale?.[0] ?? 0) * scaleFactor,
				rescaleMax: (visibleRasterLayer.rescale?.[1] ?? 1) * scaleFactor,
				colormap: visibleRasterLayer.colormap,
				colormapReversed: visibleRasterLayer.colormapReversed
			};
		} catch (error) {
			console.error('Error processing raster data for popover:', error);
			return null;
		} finally {
			if (showLoading) isLoading.set(false);
		}
	}

	// Dismiss any open point/cluster popover, e.g. when the zoom level changes and its
	// contents (the study list for a cluster) no longer reflect the current view.
	// Home button: back to the default world view, un-rotated and flat. Closes
	// popovers and any spiderfied group explicitly, since a reset that's only a
	// pan (already at the default zoom) wouldn't trigger the zoom-based closing.
	// Filters and layers are left alone.
	function resetMapView() {
		if (!map) return;
		closePointPopovers();
		clearSpiderfy(map);
		map.flyTo({ center: DEFAULT_CENTER, zoom: DEFAULT_ZOOM, bearing: 0, pitch: 0 });
	}

	function closePointPopovers() {
		showPopover = false;
		showMultiPointPopover = false;
		popoverCoordinates = null;
		popoverProperties = null;
		resetRasterTab();
		multiPointFeatures = [];
	}

	// Same staleness problem as the zoomstart listener above, but for filter
	// changes: a cluster's list popover was staying open (showing studies that
	// no longer match) after the user picked a different pathogen/age/syndrome
	// and the underlying dots had already updated or disappeared.
	$: if ($filteredPointsData) {
		closePointPopovers();
	}

	// Drops the raster tab and any deferred CI label, and invalidates pending fetches for
	// them (rasterTabRequest also guards the empty-map popup's deferred CI).
	function resetRasterTab() {
		rasterTabRequest++;
		rasterTabProperties = null;
		rasterTabLoading = false;
		popoverCILabel = null;
	}

	// A single study's popup gets a Raster tab when a visible raster covers the study's
	// location. A fanned-out (spiderfied) dot is drawn away from the study, so it carries
	// the true location as siteLng/siteLat; otherwise the dot's own position is used.
	async function loadRasterTab(properties: any, coordinates: [number, number]) {
		const site: [number, number] =
			typeof properties?.siteLng === 'number' && typeof properties?.siteLat === 'number'
				? [properties.siteLng, properties.siteLat]
				: coordinates;
		if (!findVisibleRasterLayerAtCoordinate($rasterLayers, site[0], site[1])) return;

		const request = ++rasterTabRequest;
		rasterTabLoading = true;
		// Show the value as soon as it's read; the CI (from the _SE raster, slow on its
		// first load) fills in when ready. With the _SE raster already cached the label
		// can arrive before rasterProps is stored, so hold it until then.
		let earlyLabel: string | null = null;
		const rasterProps = await buildRasterPopupProps(site, {
			onDeferredCI: (label) => {
				if (request !== rasterTabRequest) return;
				if (rasterTabProperties) rasterTabProperties = { ...rasterTabProperties, prevalence: label };
				else earlyLabel = label;
			}
		});
		if (request !== rasterTabRequest) return; // popup closed or replaced meanwhile
		rasterTabLoading = false;
		// null (e.g. no data there) removes the tab
		rasterTabProperties = rasterProps && earlyLabel ? { ...rasterProps, prevalence: earlyLabel } : rasterProps;
	}

	function handlePointClick(event: CustomEvent) {
		console.log('Map.svelte: handlePointClick called with:', event.detail);
		showPopover = false;
		showMultiPointPopover = false;
		popoverCoordinates = null;
		popoverProperties = null;
		resetRasterTab();
		multiPointFeatures = [];

		const { coordinates, properties, multipleFeatures } = event.detail;

		// Co-located cluster leaves forwarded directly from the cluster click handler
		if (multipleFeatures && multipleFeatures.length > 0) {
			popoverCoordinates = coordinates;
			multiPointFeatures = multipleFeatures;
			showMultiPointPopover = true;
			return;
		}

		// Check if there are multiple features at this location
		if (map) {
			const clickPoint = map.project(coordinates);
			const overlappingFeatures = detectOverlappingFeatures(map, coordinates, clickPoint);

			if (overlappingFeatures.length > 1) {
				// Multiple points at this location - show selection menu
				console.log(`Found ${overlappingFeatures.length} overlapping features`);
				popoverCoordinates = coordinates;
				multiPointFeatures = overlappingFeatures;
				showMultiPointPopover = true;
				return;
			}
		}

		// Single point - show regular popover, plus a Raster tab if a raster covers it
		console.log('Extracted properties:', properties);
		popoverCoordinates = coordinates;
		popoverProperties = properties;
		showPopover = true;
		loadRasterTab(properties, coordinates);
	}


	onMount(async () => {
		// Register this component's ensureLayerOrder function globally for access from stores
		(window as any).__mapComponent = {
			ensureLayerOrder
		};

		const urlParams = await preloadData();
		if (urlParams.center) initialCenter = urlParams.center;
		if (urlParams.zoom) initialZoom = urlParams.zoom;
		if (urlParams.styleId) initialStyleId = urlParams.styleId;
		if (urlParams.opacity !== undefined) {
			globalOpacity = urlParams.opacity;
			updateAllRasterLayersOpacity(urlParams.opacity / 100);
		}

		if (initialStyleId) {
			const styleFromId = getStyleById(initialStyleId);
			if (styleFromId) {
				selectedMapStyle.set(styleFromId);
			} else {
				console.warn(`Initial style ID "${initialStyleId}" not found. Using default.`);
			}
		}
	});

	onDestroy(() => {
		// Clean up global reference
		if ((window as any).__mapComponent) {
			delete (window as any).__mapComponent;
		}

		// Clean up event listeners
		if (map) {
			map.off('mousemove', handleCursorChange);
			map.off('mousemove', debouncedHoverFast);
			map.off('mousemove', debouncedHoverDebug);
			map.off('zoomstart', closePointPopovers);
		}
	});

	$: if (map && isStyleLoaded) {
		// Wait for map to be idle before serializing URL
		if (map.loaded()) {
			map.once('idle', () => {
				if (map) {
					serializeFiltersToUrl(map, globalOpacity);
				}
			});
		}
	}

	// Function to ensure layer order after visualization changes
	export function ensureLayerOrder() {
		if (
			map &&
			isStyleLoaded &&
			rasterLayerManager &&
			typeof rasterLayerManager.ensureCorrectLayerOrder === 'function'
		) {
			console.log('Map.svelte: Ensuring layer order after visualization change');
			// Use idle event to ensure map has finished rendering before adjusting layers
			map.once('idle', () => {
				rasterLayerManager.ensureCorrectLayerOrder();
			});
		}
	}

	// Function to handle raster visibility changes
	export function handleRasterVisibilityChange() {
		if (
			map &&
			isStyleLoaded &&
			rasterLayerManager &&
			typeof rasterLayerManager.ensureCorrectLayerOrder === 'function'
		) {
			console.log('Map.svelte: Raster visibility changed, ensuring layer order');
			// Use idle event to ensure map has finished rendering
			map.once('idle', () => {
				rasterLayerManager.ensureCorrectLayerOrder();
			});
		}
	}
</script>

<div class="relative h-full">
	<MapCore
		{initialCenter}
		{initialZoom}
		{initialStyleId}
		bind:map
		on:ready={handleMapReady}
		on:styleChange={handleStyleChange}
		on:click={handleMapClick}
	/>

	{#if map}
		<MapControls {map} position="top-right" />
	{/if}

	{#if map && isStyleLoaded}
		<RasterLayerManager {map} {isStyleLoaded} bind:globalOpacity bind:this={rasterLayerManager} />
	{/if}

	{#if map && isStyleLoaded}
		<MapLayer {map} on:pointclick={handlePointClick} />
	{/if}

	<div class="absolute left-6 top-28 z-10 hidden sm:block">
		<LayerManager />
	</div>


	{#if map && popoverCoordinates}
		{#if showMultiPointPopover && multiPointFeatures.length > 0}
			<MultiPointPopover
				{map}
				coordinates={popoverCoordinates}
				features={multiPointFeatures}
				visible={showMultiPointPopover}
				on:close={() => {
					showMultiPointPopover = false;
					multiPointFeatures = [];
				}}
			/>
		{:else if showPopover && popoverProperties}
			<MapPopover
				{map}
				coordinates={popoverCoordinates}
				properties={popoverProperties}
				visible={showPopover}
				rasterTab={rasterTabProperties}
				{rasterTabLoading}
				prevalenceOverride={popoverCILabel}
				on:close={() => {
					// Clear the closed popup's extras, but don't bump rasterTabRequest: a close
					// can arrive while a new click is fetching, and must not cancel it. New
					// clicks (and zoom/filter closes) bump it via resetRasterTab.
					showPopover = false;
					rasterTabProperties = null;
					rasterTabLoading = false;
					popoverCILabel = null;
				}}
			/>
		{/if}
	{/if}

	<!-- Design types legend panel: disabled per PI request (always-visible bottom panel
	     removed from the map). Keeping the component and this call commented out, rather
	     than deleting them, so the design-type/color-swatch info is easy to reference when
	     it gets integrated into the Active Layers panel instead. -->
	<!-- {#if map && isStyleLoaded && $filteredPointsData.features.length > 0}
		<MapLegend visible={true} />
	{/if} -->

	<!-- RasterLegend moved into MapPopover — shown at bottom of raster click popup -->

	<!-- Raster Data Overlay - shows red pixels for all raster data -->
	{#if map && isStyleLoaded}
		<RasterDataOverlay {map} visible={showRasterDataOverlay} />
	{/if}

	<!-- Toggle moved to Settings modal -->

	<!-- Debug Panel -->
	<!-- 	<div
		class="fixed right-4 top-40 z-[100] max-w-sm rounded-lg bg-white/95 p-3 font-mono text-xs shadow-lg"
	>
		<div class="mb-2 text-sm font-bold">Debug Info</div>

		{#if debugInfo.hoverCoords}
			<div class="mb-2 border-b border-gray-200 pb-2">
				<div class="font-bold text-purple-600">Hover Info:</div>
				<div>
					Coords: [{debugInfo.hoverCoords[0].toFixed(4)}, {debugInfo.hoverCoords[1].toFixed(4)}]
				</div>
				{#if debugInfo.hoverInRaster}
					<div class="text-purple-600">Raster: {debugInfo.hoverRasterName}</div>
					{#if debugInfo.hoverRasterValue !== null}
						<div class="font-bold text-purple-600">Value: {debugInfo.hoverRasterValue}%</div>
					{:else}
						<div class="text-orange-500">No data at hover</div>
					{/if}
				{:else}
					<div class="text-gray-500">Not over raster</div>
				{/if}
			</div>
		{/if}

		{#if debugInfo.lastClick}
			<div class="font-bold text-blue-600">Click Info:</div>
			<div>Click: [{debugInfo.lastClick[0].toFixed(4)}, {debugInfo.lastClick[1].toFixed(4)}]</div>
		{/if}
		{#if debugInfo.pixelCoords}
			<div>Pixel: ({debugInfo.pixelCoords.x}, {debugInfo.pixelCoords.y})</div>
		{/if}
		<div class="mt-1 border-t border-gray-200 pt-1">
			{#if debugInfo.rasterClicked}
				<div class="font-bold text-blue-600">✓ Raster Layer Found</div>
				{#if debugInfo.rasterName}
					<div class="text-xs text-blue-600">Layer: {debugInfo.rasterName}</div>
				{/if}
				{#if debugInfo.rasterValue !== null}
					<div class="mt-1 font-bold text-green-600">✓ Data Value: {debugInfo.rasterValue}%</div>
				{:else if debugInfo.error && debugInfo.error.includes('no-data')}
					<div class="mt-1 text-orange-600">⚠ No Data (Ocean/Outside Coverage)</div>
				{/if}
			{:else if debugInfo.lastClick}
				<div class="text-gray-500">✗ No Raster Layer at Click</div>
			{/if}
		</div>
		{#if debugInfo.error && !debugInfo.error.includes('no-data')}
			<div class="mt-1 text-xs text-red-600">{debugInfo.error}</div>
		{/if}
		{#if !debugInfo.lastClick && !debugInfo.hoverCoords}
			<div class="text-gray-500">Move mouse over map to see hover info</div>
		{/if}
	</div> -->

	<!-- Hover Tooltip - follows mouse cursor -->
	{#if debugInfo.hoverInRaster && debugInfo.hoverRasterValue !== null && debugInfo.hoverMousePos && !showPopover && !showMultiPointPopover}
		<!-- Red pixel indicator for testing - centered on mouse position -->
		<div
			class="pointer-events-none fixed z-[999] h-2 w-2 bg-red-500"
			style="left: {debugInfo.hoverMousePos.x}px; top: {debugInfo.hoverMousePos
				.y}px; transform: translate(-50%, -50%); border: 1px solid white;"
		></div>
		<!-- Tooltip positioned exactly at cursor -->
		<div
			class="pointer-events-none fixed z-[1000] whitespace-nowrap rounded bg-black/90 px-2 py-1 text-xs text-white"
			style="left: {debugInfo.hoverMousePos.x}px; top: {debugInfo.hoverMousePos
				.y}px; transform: translate(-50%, -50%);"
		>
			Prevalence: {debugInfo.hoverRasterValue?.toFixed(2)}%
		</div>
	{/if}

	{#if $isLoading}
		<div class="alert fixed bottom-6 left-4 z-[1000] w-auto shadow-lg">
			<span class="text-sm font-medium">{$loadingMessage || 'Loading...'}</span>
		</div>
	{/if}

	{#if $skippedRowsCount > 0 && !skippedRowsWarningDismissed}
		<div class="alert alert-warning fixed top-4 left-1/2 z-[1000] w-auto -translate-x-1/2 shadow-lg">
			<span class="text-sm font-medium">
				{$skippedRowsCount} data {$skippedRowsCount === 1 ? 'row was' : 'rows were'} skipped — missing or invalid coordinates in the source file.
			</span>
			<button
				class="btn btn-ghost btn-xs"
				aria-label="Dismiss"
				on:click={() => (skippedRowsWarningDismissed = true)}
			>
				✕
			</button>
		</div>
	{/if}

	{#if $dataError}
		<div class="error-overlay">
			<div class="error-container">
				<div class="error-icon">⚠️</div>
				<div class="error-message">Error: {$dataError}</div>
				<button
					class="retry-button"
					on:click={() => loadPointsData('/data/processed_geodata.geojson', true)}
				>
					Retry
				</button>
			</div>
		</div>
	{/if}
</div>

<style>
	/* Error display */
	.error-overlay {
		position: absolute;
		top: 0;
		left: 0;
		right: 0;
		bottom: 0;
		background-color: rgba(255, 255, 255, 0.85);
		display: flex;
		justify-content: center;
		align-items: center;
		z-index: 1001; /* Ensure it's above map */
	}

	.error-container {
		background-color: white;
		border-radius: 8px;
		box-shadow: 0 4px 12px rgba(0, 0, 0, 0.15);
		padding: 20px;
		max-width: 400px;
		text-align: center;
	}

	.error-icon {
		font-size: 36px;
		margin-bottom: 10px;
	}

	.retry-button {
		/* Basic button styling */
		padding: 8px 16px;
		margin-top: 15px;
		border: none;
		border-radius: 4px;
		background-color: hsl(var(--p)); /* Use primary color */
		color: hsl(var(--pc)); /* Use primary content color */
		cursor: pointer;
		transition: background-color 0.2s;
	}

	.retry-button:hover {
		background-color: hsl(var(--p) / 0.8); /* Slightly darker on hover */
	}
</style>
