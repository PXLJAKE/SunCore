<!-- SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
  // The only module that imports the plan's ECharts parts: loaded on demand with the plan view.
  // The shared `echarts-core` chunk carries line, grid, tooltip, legend, markLine and the
  // canvas renderer; the Gantt (`custom`) and the zoom (`dataZoom`) live in `echarts-plan`.
  import { CustomChart, LineChart } from 'echarts/charts';
  import {
    AxisPointerComponent,
    DataZoomInsideComponent,
    GridComponent,
    LegendComponent,
    MarkAreaComponent,
    MarkLineComponent,
    TooltipComponent,
  } from 'echarts/components';
  import { init, use, type ECharts } from 'echarts/core';
  import { CanvasRenderer } from 'echarts/renderers';
  import { mount, onMount, unmount, untrack } from 'svelte';
  import {
    i18n,
    t,
    tClock,
    tDateTime,
    tNumber,
    tPercent,
    tPower,
    tTime,
    type MessageKey,
  } from '../i18n/index.svelte';
  import { priceUnit, toShown } from '../money';
  import type { ActualData } from '../plan/actual';
  import {
    buildOption,
    chartHeight,
    segColor,
    type ChartColors,
    type ChartLabels,
  } from '../plan/chartOption';
  import { planColors, readChartTheme, withChartTheme } from '../charts/theme';
  import type { CompareSeries } from '../plan/compare';
  import { BATTERY_LANE, type GanttLane, type SegKind } from '../plan/gantt';
  import { indexAt, type ChartData, type TargetLines } from '../plan/model';
  import type { TimeWindow } from '../plan/target';
  import { tipGroups, type TipKey } from '../plan/tooltip';
  import { FULL, applyZoom, isZoomed, visibleSpan, zoomKey, type ZoomAction } from '../plan/zoom';
  import Icon from '../ui/Icon.svelte';
  import PlanTooltip from './PlanTooltip.svelte';

  use([
    LineChart,
    CustomChart,
    GridComponent,
    TooltipComponent,
    LegendComponent,
    MarkLineComponent,
    MarkAreaComponent,
    DataZoomInsideComponent,
    AxisPointerComponent,
    CanvasRenderer,
  ]);

  const SEG_LABEL: Record<SegKind, MessageKey> = {
    prefer_on: 'plan.seg.prefer_on',
    allowed: 'plan.seg.allowed',
    prefer_off: 'plan.seg.prefer_off',
    charge: 'plan.seg.charge',
    discharge: 'plan.seg.discharge',
    lock: 'plan.seg.lock',
    run: 'plan.seg.run',
    partial: 'plan.seg.partial',
    start: 'plan.seg.start',
  };

  const TIP_LABEL: Record<TipKey, MessageKey> = {
    pv: 'plan.s.pv_p50',
    house: 'plan.s.house',
    devices: 'plan.s.devices',
    grid_import: 'plan.s.grid_import',
    grid_export: 'plan.s.grid_export',
    charge: 'plan.s.charge',
    discharge: 'plan.s.discharge',
    soc: 'plan.s.soc',
    import_price: 'plan.s.import_price',
    export_price: 'plan.s.export_price',
    compared_battery: 'plan.s.compared_battery',
    compared_soc: 'plan.s.compared_soc',
  };

  interface Props {
    data: ChartData;
    window: TimeWindow;
    lines: TargetLines;
    nowMs: number;
    currency: string;
    /** Accessible name of the chart; the text alternative sits next to it. */
    label: string;
    describedby?: string;
    actual?: ActualData | null;
    lanes?: readonly GanttLane[];
    compare?: CompareSeries | null;
    /** The decision a link points at. */
    marker?: { atMs: number; fromMs: number; toMs: number } | null;
    deviceName: (id: string) => string;
    /** Name of the PNG, without extension. */
    filename: string;
  }
  let {
    data,
    window: win,
    lines,
    nowMs,
    currency,
    label,
    describedby,
    actual = null,
    lanes = [],
    compare = null,
    marker = null,
    deviceName,
    filename,
  }: Props = $props();

  let el: HTMLDivElement | undefined = $state();
  let chart: ECharts | undefined;
  let width = $state(800);
  /** Bumped when the theme changes so the colours are read again. */
  let themeTick = $state(0);
  let zoom = $state({ ...FULL });
  let colors = $state<ChartColors | null>(null);
  let tip: ReturnType<typeof mount> | null = null;

  const compact = $derived(width < 560);
  const height = $derived(chartHeight(compact, compare !== null, lanes.length));
  const zoomed = $derived(isZoomed(zoom));
  const visible = $derived(visibleSpan(win.fromMs, win.toMs, zoom));

  /** Colours from the design tokens (chart theme, ADR-0019). */
  const readColors = (node: HTMLElement): ChartColors => planColors(readChartTheme(node));

  const dayFormat = (ms: number): string =>
    new Intl.DateTimeFormat(i18n.locale, {
      weekday: 'short',
      day: 'numeric',
      timeZone: i18n.timeZone,
    }).format(new Date(ms));

  const unit = $derived(priceUnit(currency));
  const price = (v: number): string =>
    tNumber(toShown(v, unit), { maximumFractionDigits: unit.factor === 1 ? 3 : 1 });
  const laneName = (id: string): string =>
    id === BATTERY_LANE ? t('plan.lane.battery') : deviceName(id);

  function tooltipFor(index: number, ms: number): HTMLElement {
    if (tip) {
      void unmount(tip);
      tip = null;
    }
    const root = document.createElement('div');
    const first = data.start[index];
    if (first === undefined || !colors) return root;
    const end = index + 1 < data.start.length ? data.start[index + 1]! : data.endMs;
    const inPlan = ms >= first && ms < end;
    const from = inPlan ? first : ms;
    const { groups, hasMeasured } = tipGroups({
      data,
      index,
      inPlan,
      ms,
      actual,
      lanes,
      compare,
      colors,
      texts: {
        label: (key) => t(TIP_LABEL[key]),
        segment: (kind) => t(SEG_LABEL[kind]),
        off: t('plan.seg.none'),
        laneName,
        power: tPower,
        percent: tPercent,
        price: (v) => t('plan.tt.per_kwh', { price: price(v), currency: `${unit.sign}/kWh` }),
        range: (lo, hi) => t('plan.tt.range', { lo: tPower(lo), hi: tPower(hi) }),
      },
    });
    tip = mount(PlanTooltip, {
      target: root,
      props: {
        title: inPlan
          ? t('plan.tt.when', { from: tTime(new Date(from)), to: tTime(new Date(end)) })
          : tTime(new Date(from)),
        groups,
        hasMeasured,
        hasPlan: inPlan,
        reasons: inPlan ? (data.reasons[index] ?? []) : [],
      },
    });
    return root;
  }

  function labels(): ChartLabels {
    return {
      panelPower: t('plan.panel.power'),
      panelFlows: t('plan.panel.flows'),
      panelSoc: t('plan.panel.soc'),
      panelPrice: t('plan.panel.price', { currency: unit.sign }),
      pvBand: t('plan.s.pv_band'),
      pv: t('plan.s.pv_p50'),
      house: t('plan.s.house'),
      devices: t('plan.s.devices'),
      gridImport: t('plan.s.grid_import'),
      gridExport: t('plan.s.grid_export'),
      charge: t('plan.s.charge'),
      discharge: t('plan.s.discharge'),
      soc: t('plan.s.soc'),
      importPrice: t('plan.s.import_price'),
      exportPrice: t('plan.s.export_price'),
      morningBuffer: (pct) => t('plan.line.morning', { soc: tPercent(pct) }),
      eveningTarget: (pct) => t('plan.line.evening', { soc: tPercent(pct) }),
      now: t('plan.now'),
      decision: t('plan.at.marker'),
      measured: t('plan.tt.actual'),
      planned: t('plan.tt.planned'),
      comparedSoc: t('plan.s.compared_soc'),
      comparedBattery: t('plan.s.compared_battery'),
      laneName,
      power: (w) => tPower(w),
      percent: (pct) => tPercent(pct),
      price,
      axisTime: (ms) => {
        const c = tClock(new Date(ms));
        return c.hour === 0 && c.minute === 0 ? dayFormat(ms) : tTime(new Date(ms));
      },
      tooltip: tooltipFor,
    };
  }

  onMount(() => {
    if (!el) return;
    chart = init(el, undefined, { renderer: 'canvas' });
    chart.on('datazoom', (p) => {
      const e = p as { batch?: { start: number; end: number }[]; start?: number; end?: number };
      const r = e.batch?.[0] ?? e;
      if (typeof r.start === 'number' && typeof r.end === 'number') {
        zoom = { start: r.start, end: r.end };
      }
    });
    const resize = new ResizeObserver(() => {
      if (!el) return;
      width = el.clientWidth;
      chart?.resize();
    });
    resize.observe(el);
    // Colours follow the theme: the system scheme and the `data-theme` override of the root.
    const media = window.matchMedia('(prefers-color-scheme: dark)');
    const bump = (): void => void (themeTick += 1);
    media.addEventListener('change', bump);
    const watch = new MutationObserver(bump);
    watch.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['data-theme', 'style'],
    });
    return () => {
      resize.disconnect();
      watch.disconnect();
      media.removeEventListener('change', bump);
      if (tip) void unmount(tip);
      chart?.dispose();
      chart = undefined;
    };
  });

  // A new window starts unzoomed.
  let windowKey = '';
  $effect(() => {
    const key = `${win.fromMs}|${win.toMs}`;
    if (key === windowKey) return;
    windowKey = key;
    zoom = { ...FULL };
  });

  // One setOption per change of data, locale, theme or width: ECharts diffs the series. The zoom
  // is read untracked (zooming must not rebuild the option) and handed in so it survives.
  $effect(() => {
    void themeTick;
    if (!chart || !el) return;
    const theme = readChartTheme(el);
    const c = planColors(theme);
    colors = c;
    const built = buildOption({
      data,
      lines,
      nowMs,
      colors: c,
      labels: labels(),
      compact,
      window: win,
      actual,
      lanes,
      compare,
      marker,
    });
    const option = withChartTheme(built, theme) as { dataZoom: Record<string, unknown>[] };
    const z = untrack(() => zoom);
    option.dataZoom[0] = { ...option.dataZoom[0], start: z.start, end: z.end };
    chart.setOption(option, { notMerge: true });
  });

  function act(action: ZoomAction): void {
    const next = applyZoom(zoom, action);
    zoom = next;
    chart?.dispatchAction({ type: 'dataZoom', start: next.start, end: next.end });
  }

  function onKey(e: KeyboardEvent): void {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const action = zoomKey(e.key);
    if (!action) return;
    e.preventDefault();
    act(action);
  }

  function download(): void {
    if (!chart || !el) return;
    const url = chart.getDataURL({
      type: 'png',
      pixelRatio: 2,
      backgroundColor: readColors(el).card,
    });
    const a = document.createElement('a');
    a.href = url;
    a.download = `${filename}.png`;
    a.click();
  }

  /** The kinds the Gantt shows, for the key under the chart. */
  const keyKinds = $derived({
    planned: [...new Set(lanes.flatMap((l) => l.planned.map((x) => x.kind)))],
    measured: [...new Set(lanes.flatMap((l) => l.actual.map((x) => x.kind)))],
  });

  // Keep the chart reachable for tests and the text view.
  export function reasonsAt(ms: number): number {
    return indexAt(data.start, ms);
  }
</script>

<div class="toolbar" role="group" aria-label={t('plan.zoom.label')}>
  <button
    type="button"
    class="btn secondary small"
    data-testid="zoom-left"
    aria-label={t('plan.zoom.left')}
    onclick={() => act('left')}><Icon name="prev" size={18} /></button
  >
  <button
    type="button"
    class="btn secondary small"
    data-testid="zoom-out"
    aria-label={t('plan.zoom.out')}
    onclick={() => act('out')}>−</button
  >
  <button
    type="button"
    class="btn secondary small"
    data-testid="zoom-in"
    aria-label={t('plan.zoom.in')}
    onclick={() => act('in')}>+</button
  >
  <button
    type="button"
    class="btn secondary small"
    data-testid="zoom-right"
    aria-label={t('plan.zoom.right')}
    onclick={() => act('right')}><Icon name="next" size={18} /></button
  >
  <button
    type="button"
    class="btn secondary small"
    data-testid="zoom-reset"
    disabled={!zoomed}
    onclick={() => act('reset')}>{t('plan.zoom.reset')}</button
  >
  <button
    type="button"
    class="btn secondary small png"
    data-testid="plan-chart-png"
    onclick={download}><Icon name="download" size={16} />{t('history.export.png')}</button
  >
</div>
<p class="zoom-status hint" role="status" aria-live="polite" data-testid="zoom-status">
  {#if zoomed}{t('plan.zoom.showing', {
      from: tDateTime(new Date(visible[0])),
      to: tDateTime(new Date(visible[1])),
    })}{/if}
</p>
<!-- svelte-ignore a11y_no_noninteractive_tabindex, a11y_no_noninteractive_element_interactions (keyboard zoom and pan of the chart) -->
<div
  class="frame"
  role="group"
  tabindex="0"
  aria-label={t('plan.zoom.keys')}
  data-testid="plan-chart-frame"
  onkeydown={onKey}
>
  <div
    bind:this={el}
    class="chart"
    style:height="{height}px"
    role="img"
    aria-label={label}
    aria-describedby={describedby}
    data-testid="plan-chart"
  ></div>
</div>

{#if colors && lanes.length > 0}
  <ul class="key" aria-label={t('plan.key.title')} data-testid="plan-key">
    {#each keyKinds.planned as kind (kind)}
      <li>
        <span class="sw planned" style:--c={segColor(colors, kind)} aria-hidden="true"></span>{t(
          'plan.key.planned',
          { what: t(SEG_LABEL[kind]) },
        )}
      </li>
    {/each}
    {#each keyKinds.measured as kind (kind)}
      <li>
        <span class="sw" style:--c={segColor(colors, kind)} aria-hidden="true"></span>{t(
          'plan.key.measured',
          { what: t(SEG_LABEL[kind]) },
        )}
      </li>
    {/each}
  </ul>
{/if}

<style>
  .toolbar {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
  }
  .toolbar .btn {
    min-width: 44px;
  }
  .png {
    margin-inline-start: auto;
  }
  .zoom-status {
    margin: 0;
    min-height: 1.45em;
  }
  .frame {
    min-width: 0;
    border-radius: 6px;
  }
  .frame:focus-visible {
    outline: 3px solid var(--primary-color);
    outline-offset: 2px;
  }
  .chart {
    width: 100%;
    min-width: 0;
    touch-action: pan-y;
  }
  .key {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 16px;
    margin: 0;
    padding: 0;
    list-style: none;
    font-size: 0.875rem;
    color: var(--secondary-text-color);
  }
  .sw {
    display: inline-block;
    width: 18px;
    height: 10px;
    margin-inline-end: 6px;
    border-radius: 2px;
    background: var(--c);
    vertical-align: baseline;
  }
  .sw.planned {
    background: color-mix(in srgb, var(--c) 40%, transparent);
    border: 1.5px solid var(--c);
    box-sizing: border-box;
  }
</style>
