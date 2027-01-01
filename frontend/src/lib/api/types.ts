// SPDX-License-Identifier: Apache-2.0
// Friendly aliases for the generated OpenAPI types (schema.d.ts, `npm run gen:api`).
import type { components } from './schema';

type S = components['schemas'];

export type Quality = S['FlowOut']['quality'];
export type FlowValue = S['FlowOut'];
export type Flows = S['FlowsOut'];
export type Health = S['HealthOut'];
export type Lab = S['LabOut'];
export type LabSettings = S['LabSettings'];
export type Info = S['InfoOut'];
export type OperatingMode = S['OperatingMode'];
export type Decision = S['Decision'];
export type ControlState = S['ControlState'];
export type DeviceControlState = S['DeviceControlState'];
export type HeatPumpLive = S['HeatPumpLive'];
export type Diagnostics = S['DiagnosticsOut'];
export type DecisionKind = S['DecisionKind'];
export type SiteControlState = S['SiteControlState'];
export type PowerEstimate = S['PowerEstimate'];
export type OverrideCommand = S['OverrideCommand'];
export type OverridePolicy = S['OverridePolicy'];
export type Reason = S['Reason'];
export type VerificationView = S['VerificationView'];
export type VerificationPhase = S['VerificationPhase'];
export type SiteConfig = S['SiteConfig'];
export type PvArray = S['PvArray'];
export type GridConfig = S['GridConfig'];
export type BatteryConfig = S['BatteryConfig'];
export type EntityRef = S['EntityRef'];
export type EntityCandidate = S['EntityCandidateOut'];
export type ValidationIssue = S['ValidationIssueOut'];

export type Param = S['ParamOut'];
export type ParamsListing = S['ParamsOut'];
export type ParamsApplied = S['ParamsApplied'];
export type ParamValue = Param['value'];
export type SolverStats = S['SolverStats'];

export type ConfigSectionName =
  | 'site'
  | 'region'
  | 'tariff'
  | 'forecast'
  | 'devices'
  | 'goals'
  | 'operation'
  | 'wizard'
  | 'battery'
  | 'mqtt'
  | 'notifications'
  | 'inverter';
export type RegionConfig = S['RegionConfig'];
export type TariffConfig = S['TariffConfig'];
export type ForecastConfig = S['ForecastConfig'];
export type DevicesConfig = S['DevicesConfig'];
export type GoalsConfig = S['GoalsConfig'];
export type OneOffGoal = S['OneOffGoal'];
export type BatterySettings = S['BatterySettings'];
export type OperationConfig = S['OperationConfig'];
export type WizardState = S['WizardState'];
export type DeviceConfig = S['DeviceConfig'];
export type DeviceKind = DeviceConfig['kind'];
export type ControlSpec = DeviceConfig['control'];
export type PowerModel = S['PowerModel'];
export type PowerModelKind = PowerModel['kind'];
export type ComfortBand = S['ComfortBand'];
export type ImportTariff = S['ImportTariff'];
export type ExportTariff = S['ExportTariff'];
export type ExportTier = S['ExportTier'];
export type BatteryTarget = S['BatteryTarget'];
export type DeviceTemplate = S['DeviceTemplate'];
export type TariffTemplate = S['TariffTemplate'];
export type ForecastTemplate = S['ForecastTemplate'];
export type RegionTemplate = S['RegionTemplate'];
export type RoleSpec = S['RoleSpec'];
export type Suggestion = S['SuggestionOut'];
export type ConfigHistoryEntry = S['ConfigHistoryEntryOut'];
export type ImportResult = S['ImportResultOut'];
export type HistoryRestore = S['HistoryRestoreOut'];
export type TemplateKind = 'device' | 'tariff' | 'forecast' | 'region' | 'battery';
export type TemplateList = S['TemplateListOut'];
export type TemplateSummary = S['TemplateSummaryOut'];
export type TemplateDetail = S['TemplateDetailOut'];
export type EnergyPrefs = S['EnergyPrefsOut'];
export type CheckResult = S['CheckOut'];
export type CheckItem = S['CheckItemOut'];
export type PreviewResult = S['PreviewOut'];
export type PreviewItem = S['PreviewItemOut'];

export type PlanView = S['PlanView'];
export type Plan = S['Plan'];
export type PlanInterval = S['PlanInterval'];
export type PlanSource = Plan['source'];
export type PlanSummary = S['PlanSummary'];
export type PlanStatus = S['PlanStatusView'];
export type ReplanAck = S['ReplanAck'];
export type IntervalFlows = S['IntervalFlows'];
export type BatteryBand = S['BatteryBand'];
export type PriceReport = S['PriceReport'];
export type PvForecastView = S['PvForecastView'];
export type ForecastAccuracyView = S['ForecastAccuracyView'];
export type LoadModelView = S['LoadModelView'];
export type AccuracySourceView = S['AccuracySourceView'];
export type AccuracyRecord = S['AccuracyRecord'];
export type RiskView = S['RiskView'];
export type BatteryModelView = S['BatteryModelView'];
export type RiskTarget = S['RiskTargetView'];
export type BlendedView = S['BlendedView'];
export type CalibrationView = S['CalibrationView'];
export type BatteryControlState = S['BatteryControlState'];
export type BatteryAction = S['BatteryAction'];
export type ManualChargeRequest = S['ManualChargeRequest'];
export type BatteryAdapterSuggestion = S['BatteryAdapterSuggestionOut'];
export type BatteryModel = S['BatteryModel'];
export type BatteryStrategy = S['BatteryStrategy'];
export type RiskLevel = S['RiskLevel'];
export type GridChargePolicy = S['GridChargePolicy'];
export type WeeklySchedule = S['WeeklySchedule'];
export type TouWindow = S['TouWindow'];
export type TouTariff = S['TouTariff'];
export type TouPeriod = S['TouPeriod'];
export type PriceFormula = S['PriceFormula'];
export type GridFeeWindow = S['GridFeeWindow'];
export type ModbusLink = S['ModbusLink'];
export type BatteryTemplate = S['BatteryTemplate'];
export type ForecastSourceConfig = S['ForecastSourceConfig'];
export type LoadForecastConfig = S['LoadForecastConfig'];

export type Granularity = S['Granularity'];
export type HistorySummary = S['SummaryOut'];
export type HistoryBucket = S['BucketOut'];
export type HistorySankey = S['SankeyOut'];
export type HistoryHeatmap = S['HeatmapOut'];
export type HistoryCycles = S['CyclesOut'];
export type HistorySkill = S['ForecastSkillOut'];
export type HistoryDevices = S['DeviceHistoryOut'];
export type HistorySeries = S['SeriesResponse'];
export type PlanAt = S['PlanAtOut'];
export type PlanCompare = S['PlanCompareOut'];
export type IntervalDiff = S['IntervalDiffOut'];

export type SnapshotMessage = S['SnapshotMessage'];
export type PlanMessage = S['PlanMessage'];
export type FlowsMessage = S['FlowsMessage'];
export type HealthMessage = S['HealthMessage'];
export type DecisionsMessage = S['DecisionsMessage'];
export type ControlMessage = S['ControlMessage'];
export type LiveMessage =
  SnapshotMessage | FlowsMessage | HealthMessage | DecisionsMessage | ControlMessage | PlanMessage;

export type EvSpec = S['EvSpec'];
export type ProgramSpec = S['ProgramSpec'];
export type ThermalSpec = S['ThermalSpec'];
export type LoadpointControl = S['LoadpointControl'];
export type ChargerControl = S['ChargerControl'];
export type FlexView = S['FlexOut'];
export type EvState = S['EvState'];
export type EvMode = S['EvMode'];
export type EvTarget = S['EvTarget'];
export type ProgramJob = S['ProgramJob'];
export type JobState = S['JobState'];
export type GridStatus = S['GridStatusOut'];
export type GridEvent = S['GridEventOut'];
export type MonthPeak = S['MonthPeakOut'];
export type GridEvents = S['GridEventsOut'];
export type HaEntitiesStatus = S['HaEntitiesStatusOut'];
export type NotificationsConfig = S['NotificationsConfig'];
export type NotificationsStatus = S['NotificationsStatusOut'];
export type NotificationTest = S['NotificationTestOut'];
export type MqttConfig = S['MqttConfig-Output'];

export type DecisionExplain = S['DecisionExplainOut'];
export type DecisionOrigin = S['Origin'];

/** One page of the decision log: `ids[i]` is the row id of `items[i]`. */
export interface DecisionPage {
  items: Decision[];
  ids: number[];
  total: number;
}

export type BacktestRun = S['BacktestRunOut'];
export type BacktestRequest = S['BacktestRequest'];
export type BacktestResult = S['BacktestResult'];
export type BacktestTotals = S['BacktestTotals'];
export type BacktestDay = S['DayResult'];
export type BacktestFigures = S['RunFigures'];
export type BatteryOverlay = S['BatteryOverlay'];
export type TariffOverlay = S['TariffOverlay'];
