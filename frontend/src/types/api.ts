export type UserRole = 'admin' | 'user';

export type PlanTier = 'standard' | 'pro';

export type EdaEngine = 'jlc' | 'kicad';

export interface AuthUser {
  username: string;
  display_name: string;
  role: UserRole;
  active: boolean;
  max_projects?: number;
  project_count?: number;
  workspace_root?: string;
  created_at?: string;
  last_login_at?: string;
  plan_tier?: PlanTier;
  plan_name?: string;
  subscription_status?: string;
  phone_number?: string;
  phone_masked?: string;
  phone_bound?: boolean;
  base_included_tokens?: number;
  bonus_tokens?: number;
  bonus_tokens_display?: string;
  included_tokens?: number;
  included_tokens_display?: string;
  used_tokens_cycle?: number;
  used_tokens_display?: string;
  remaining_included_tokens?: number;
  remaining_included_display?: string;
  overage_enabled?: boolean;
  wallet_balance_cny?: number;
  preferred_model_id?: string;
  tianbo_free_fab_remaining?: number;
  tianbo_free_fab_limit?: number;
}

export type ThinkingLevel = '' | 'minimal' | 'low' | 'medium' | 'high' | 'xhigh';

export type DesignEngine = 'llm_api' | 'antigravity_cli' | 'codex_cli' | 'claude_cli';

export type AgyEffort = '' | 'low' | 'medium' | 'high' | 'xhigh' | 'max';

export interface GeminiModelOption {
  id: string;
  label: string;
}

export interface LocalCliEngineStatus {
  installed: boolean;
  path: string;
  version: string;
}

export interface AntigravityCliStatus extends LocalCliEngineStatus {
  models: GeminiModelOption[];
}

export interface CliEnginesProbeMap {
  antigravity_cli?: AntigravityCliStatus;
  codex_cli?: LocalCliEngineStatus;
  claude_cli?: LocalCliEngineStatus;
}

export interface TierModelConfig {
  plan_tier: PlanTier;
  provider_name: string;
  api_protocol: 'openai' | 'anthropic' | 'gemini';
  base_url: string;
  api_key: string;
  model_name: string;
  thinking_level?: ThinkingLevel;
  design_engine?: DesignEngine;
  codex?: { model_name: string; display_name: string; effort: string };
  agy_model?: string;
  agy_effort?: AgyEffort;
  fallback_base_url: string;
  fallback_api_key: string;
  fallback_model_name: string;
  weight_multiplier: number;
  cache_discount: number;
  temperature: number;
  max_tokens: number;
  notes: string;
  updated_at?: string;
}

export interface SubscriptionInfo {
  username: string;
  plan_tier: PlanTier;
  plan_name: string;
  plan_badge: string;
  status: string;
  billing_cycle: 'monthly' | 'yearly';
  paid_activated?: boolean;
  phone_bound?: boolean;
  phone_number?: string;
  phone_masked?: string;
  base_included_tokens?: number;
  base_included_display?: string;
  bonus_tokens?: number;
  bonus_tokens_display?: string;
  included_tokens: number;
  included_tokens_display: string;
  used_tokens_cycle: number;
  used_tokens_display: string;
  raw_tokens_cycle?: number;
  raw_tokens_display?: string;
  remaining_included_tokens: number;
  remaining_included_display: string;
  overage_tokens_cycle: number;
  overage_tokens_display: string;
  usage_percent: number;
  alert_level: 'ok' | 'warn_80' | 'warn_95' | 'overage';
  overage_enabled: boolean;
  wallet_balance_cny: number;
  overage_rate_standard_per_1m_cny: number;
  overage_rate_pro_per_1m_cny: number;
  allowed_model_tiers: PlanTier[];
  max_layers: number;
  free_fab_quota_monthly: number;
  cycle_start: string;
  cycle_end: string;
  preferred_model_id: string;
}

export interface PlanCatalogItem {
  tier: PlanTier;
  name: string;
  badge: string;
  tagline: string;
  monthly_price_cny: number;
  yearly_price_cny: number;
  included_tokens: number;
  overage_rate_standard_per_1m_cny: number;
  overage_rate_pro_per_1m_cny: number;
  max_layers: number;
  free_fab_quota_monthly: number;
  allowed_model_tiers: PlanTier[];
  models_summary: string;
  highlights: string[];
}

export interface TieredModelItem {
  id: string;
  label: string;
  vendor: string;
  region: 'cn' | 'global';
  tier: PlanTier;
  provider_id: string;
  model_name: string;
  recommended_for: string[];
  context_window: string;
  weight_multiplier?: number;
  cache_discount?: number;
  locked: boolean;
  accessible: boolean;
}

export interface TokenLedgerEntry {
  id: number;
  task_type: string;
  model_tier: PlanTier;
  provider_id: string;
  model_name: string;
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens?: number;
  total_tokens: number;
  weight_multiplier?: number;
  weighted_tokens?: number;
  included_charged_tokens: number;
  overage_charged_tokens: number;
  overage_cost_cny: number;
  latency_ms: number;
  created_at: string;
}

export interface BillingOverview {
  subscription: SubscriptionInfo;
  plans: PlanCatalogItem[];
  models: TieredModelItem[];
  tianbo_quota: TianboQuota;
  model_breakdown: Array<{
    model_name: string;
    model_tier: PlanTier;
    calls: number;
    total_tokens: number;
    total_tokens_display: string;
    overage_cost_cny: number;
  }>;
  recent_usage: TokenLedgerEntry[];
  recent_transactions: Array<{
    id: string;
    tx_type: string;
    amount_cny: number;
    status: string;
    payment_channel: string;
    note: string;
    created_at: string;
  }>;
}

export interface StackupTemplate {
  code: string;
  layers: number;
  name: string;
  thickness_mm: number;
  outer_copper_oz: string;
  inner_copper_oz: string;
  material: string;
  impedance_supported: boolean;
  min_trace_mm: number;
  min_clearance_mm: number;
  se_50_width_mm: number;
  diff_90_pair_mm: [number, number];
  diff_100_pair_mm: [number, number];
  layer_map: Array<{ index: number; name: string; kicad: string; role: string; thickness_mm: number }>;
  recommended_for: string;
  tianbo_free_eligible: boolean;
}

export interface JlcEdaStatus {
  active_mode: 'desktop_wss_bridge' | 'desktop_api_gateway' | 'local_lceda_cli' | 'local_api_gateway' | 'cloud_fallback';
  mode_label: string;
  desktop_bridge: {
    connected: boolean;
    bridge_protocol?: string;
    lceda_cli_ready: boolean;
    api_gateway_ready?: boolean;
    api_gateway_url?: string;
    os: string;
    client_version: string;
    lceda_bin: string;
    lceda_version: string;
    last_heartbeat: string;
  };
  host_probe: {
    cli_found: boolean;
    cli_bin: string;
    cli_ready: boolean;
    api_gateway_ready?: boolean;
    api_gateway_url?: string;
    bridge_protocol?: string;
    desktop_app_installed: boolean;
    detected_version: string;
    min_required_cli_version: string;
    hint: string;
    action_guide?: string[];
  };
  kicad?: {
    cli_found: boolean;
    cli_ready: boolean;
    cli_bin: string;
    version: string;
    pcbnew_python?: string;
    pcbnew_ready: boolean;
    freerouting_ready: boolean;
    desktop_app_installed: boolean;
    hint: string;
  };
  recent_sessions: Array<{
    id: string;
    stage: string;
    execution_mode: string;
    status: string;
    summary: string;
    created_at: string;
  }>;
}

export interface TianboSurchargeQuote {
  is_fully_free: boolean;
  surcharge_cny: number;
  quote_mode: 'free_instant' | 'surcharge_auto' | 'manual_quote';
  free_baseline_desc: string;
  breakdown: Array<{ item: string; amount_cny: number; reason: string }>;
}

export interface JlcWorkflowState {
  stage: 'spec_ready' | 'schematic_generated' | 'schematic_locked' | 'pcb_routed' | 'fab_ready';
  schematic_generated: boolean;
  schematic_locked: boolean;
  schematic_locked_at?: string;
  pcb_routed: boolean;
  pcb_routed_at?: string;
  layers: number;
  stackup_code: string;
  last_execution_mode: string;
  erc_passed: boolean;
  drc_passed: boolean;
  jlc_scripts?: Record<string, string>;
}

export interface TianboQuota {
  username: string;
  provider: string;
  billing_month: string;
  monthly_limit: number;
  used_count: number;
  remaining_count: number;
  eligible_for_free: boolean;
  subscription_active: boolean;
  paid_activated?: boolean;
  phone_bound?: boolean;
  phone_masked?: string;
  plan_tier: PlanTier;
  priority_review: boolean;
  reset_date: string;
}

export interface TianboFabOrder {
  order_id: string;
  username: string;
  billing_month: string;
  project_name: string;
  project_dir: string;
  layers: number;
  width_mm: number;
  height_mm: number;
  thickness_mm: number;
  copper_oz: string;
  solder_mask: string;
  surface_finish: string;
  quantity: number;
  is_free_quota: boolean;
  price_cny: number;
  surcharge_cny?: number;
  quote_mode?: string;
  surcharge_breakdown?: Array<{ item: string; amount_cny: number; reason: string }>;
  gerber_path: string;
  bom_path: string;
  cpl_path: string;
  drc_violations: number;
  drc_unconnected: number;
  shipping_contact: string;
  shipping_phone: string;
  shipping_address: string;
  notes: string;
  status: string;
  status_label: string;
  tracking_number: string;
  external_erp_id: string;
  review_comment: string;
  created_at: string;
  updated_at: string;
}

export interface ProjectSummary {
  project_dir: string;
  folder_name: string;
  project_name: string;
  summary: string;
  mcu: string;
  dimensions: string;
  pin_count: number;
  has_pcb: boolean;
  pcb_count: number;
  has_sch?: boolean;
  fw_file_count?: number;
  drc_violations?: number;
  drc_unconnected?: number;
}

export interface PinoutItem {
  pin: string;
  net_name: string;
  function: string;
  description?: string;
}

export interface ProjectSpec {
  project_name: string;
  project_summary?: string;
  eda_engine?: EdaEngine;
  mechanical?: {
    width_mm?: number;
    height_mm?: number;
    thickness_mm?: number;
    layers?: number;
    stackup_code?: string;
    fillet_mm?: number;
    mounting_holes?: string;
    height_limits?: string;
    keepouts?: string;
  };
  power?: {
    input_source?: string;
    operating_voltage?: string;
    boost_or_buck?: string;
    max_current?: string;
    low_power_spec?: string;
    protection?: string[];
  };
  mcu?: {
    model?: string;
    package?: string;
    debug_interface?: string;
    firmware_framework?: string;
  };
  peripherals?: string[];
  manufacturing?: {
    fab?: string;
    finish?: string;
    faraday_cage?: boolean;
    acid_trap_chamfer?: boolean;
  };
}

export interface BomRow {
  Reference?: string;
  Designator?: string;
  Value?: string;
  Comment?: string;
  Footprint?: string;
  Package?: string;
  LCSC?: string;
  'LCSC Part #'?: string;
  LibraryType?: string;
  Qty?: number | string;
  Description?: string;
}

export interface FirmwareFileItem {
  name: string;
  rel_path: string;
  abs_path?: string;
  path?: string;
  size_bytes?: number;
  size_kb?: number;
  size?: number;
}

export interface PinCoverageItem {
  pin: string;
  net_name: string;
  function: string;
  description?: string;
  macro?: string;
  macro_prefix?: string;
  macro_index?: string;
  is_system?: boolean;
  covered?: boolean;
  bound?: boolean;
  used_in_files?: string[];
  matched_files?: string[];
}

export interface FileTreeNode {
  type: 'dir' | 'file';
  name: string;
  rel_path: string;
  abs_path: string;
  size_bytes?: number;
  ext?: string;
  kind?: string;
  children_count?: number;
  children?: FileTreeNode[];
}

export interface ProjectDetail {
  project_dir: string;
  project_name: string;
  spec: ProjectSpec;
  pinout: PinoutItem[];
  file_tree?: {
    root_name: string;
    project_dir: string;
    children: FileTreeNode[];
  };
  pinout_validation?: {
    valid: boolean;
    errors?: string[];
    warnings?: string[];
  };
  bsp_header_code?: string;
  delivery_report?: string;
  release_bundle?: string;
  cross_module_sync?: {
    pcb_needs_sync?: boolean;
    fw_needs_sync?: boolean;
  };
  hardware: {
    eda_engine?: EdaEngine;
    kicad_available?: boolean;
    lceda_available?: boolean;
    workflow?: Partial<JlcWorkflowState>;
    schematic_spec_audit?: {
      passed?: boolean;
      p0_count?: number;
      p1_count?: number;
      sheets_checked?: number;
      layout_directives_count?: number;
      summary?: string;
    } | null;
    eprj3_files?: string[];
    primary_eprj3?: string;
    kicad_pcb_files?: string[];
    kicad_sch_files?: string[];
    pcb_files: string[];
    primary_pcb: string;
    sch_files: string[];
    primary_sch: string;
    top_3d_img: string;
    bottom_3d_img: string;
    model_3d_glb?: string;
    model_3d_step?: string;
    pcb_2d_svg: string;
    sch_2d_svg: string;
    sch_2d_pages?: Array<{ name: string; abs_path: string; rel_path: string }>;
    erc?: {
      ran?: boolean;
      error_count?: number;
      warning_count?: number;
      violations?: Array<{ type?: string; severity?: string; description?: string; items?: string[] }>;
      summary?: string;
      mode?: string;
    };
    drc?: {
      violations_count?: number;
      unconnected_count?: number;
      violations?: Array<{ type?: string; severity?: string; description?: string }>;
      unconnected?: Array<{ description?: string }>;
      mode?: string;
    };
    desktop_kicad_sync?: {
      external_modified?: boolean;
      locked_count?: number;
      total_footprints?: number;
      last_sync_at?: string;
    };
    bom_file?: string;
    bom_rows?: BomRow[];
    jlc_bom_file?: string;
    jlc_cpl_file?: string;
    jlc_dfm?: {
      board_size?: string;
      min_trace?: string;
      via_spec?: string;
      basic_count?: number;
      extended_count?: number;
      estimated_cost_cny?: number;
      free_proto_eligible?: boolean;
      notes?: string[];
    };
    gerber_zip?: string | null;
    easyeda_zip?: string;
  };
  firmware: {
    has_makefile?: boolean;
    has_cmake?: boolean;
    has_platformio?: boolean;
    mcu_arch?: string;
    pio_platform?: string;
    pio_board?: string;
    files: FirmwareFileItem[];
    binaries?: { elf?: string; hex?: string; bin?: string };
    memory_usage?: {
      flash_used?: number;
      flash_total?: number;
      flash_pct?: number;
      ram_used?: number;
      ram_total?: number;
      ram_pct?: number;
    };
    pin_coverage?: {
      total_pins?: number;
      covered_count?: number;
      uncovered_count?: number;
      total?: number;
      bound?: number;
      unbound?: number;
      coverage_pct: number;
      items: PinCoverageItem[];
    };
  };
}

export interface McuProfile {
  id: string;
  name: string;
  vendor: string;
  family: string;
  arch: string;
  core: string;
  package: string;
  pio_platform?: string;
  pio_board?: string;
  flash_kb?: number;
  ram_kb?: number;
  voltage?: string;
  all_pins?: string[];
  adc_pins?: string[];
  i2c_pins?: string[];
  pwm_pins?: string[];
  special_pins?: Record<string, string>;
  common_functions?: string[];
}

export interface ProjectTemplate {
  id: string;
  title: string;
  badge: string;
  default_name: string;
  description?: string;
  spec?: ProjectSpec;
  pinout?: PinoutItem[];
}

export interface CircuitBlock {
  id: string;
  title: string;
  category: string;
  default_enabled?: boolean;
  summary?: string;
  components?: string[];
}

export interface AuditStep {
  id: string;
  step_num: string;
  title: string;
  category: string;
  mode?: string;
  selected: boolean;
  status: 'pass' | 'warn' | 'fail' | 'degraded' | 'skipped' | string;
  score: number;
  elapsed_ms?: number;
  summary: string;
  heal_scope?: string;
}

export interface SignoffGateResult {
  ready: boolean;
  status: 'pass' | 'warn' | 'fail' | string;
  score: number;
  p0_blockers: string[];
  warnings: string[];
  summary: string;
}

export interface FullAuditResult {
  timestamp: string;
  overall_score: number;
  signoff_ready: boolean;
  hardware_signoff?: SignoffGateResult;
  firmware_signoff?: SignoffGateResult;
  p0_blockers?: string[];
  electrical_lint?: {
    ran: boolean;
    p0_count: number;
    p1_count: number;
    summary?: string;
    issues?: Array<Record<string, unknown>>;
  };
  pcb_spec_audit?: {
    ran: boolean;
    passed: boolean;
    p0_count: number;
    p1_count: number;
    p0_blockers?: string[];
    p1_warnings?: string[];
    summary?: string;
    metrics?: Record<string, unknown>;
    issues?: Array<Record<string, unknown>>;
  };
  selected_steps: string[];
  pipeline_steps: AuditStep[];
  execution_log?: string[];
  custom_rules?: Record<string, unknown>;
  custom_evaluation?: {
    score?: number;
    status?: string;
    passed_count?: number;
    total_count?: number;
    passed?: number;
    total?: number;
    assertions?: Array<{ id?: string; title: string; passed: boolean; detail?: string; hard?: boolean; is_custom_item?: boolean }>;
    items?: Array<{ id?: string; title: string; passed: boolean; detail?: string; hard?: boolean }>;
  };
  dimensions?: Record<string, {
    id: string;
    title: string;
    status: string;
    score: number;
    violations_count?: number;
    physical_violations_count?: number;
    netlist_sync_count?: number;
    unconnected_count?: number;
    basic_count?: number;
    extended_count?: number;
    basic_ratio_pct?: number;
    est_feeder_fee_cny?: number;
    coverage_pct?: number;
    uncovered_count?: number;
    gcc_error_count?: number;
    gcc_warning_count?: number;
    checks?: Array<{ title: string; passed: boolean; detail?: string }>;
  }>;
}

export interface CompilerDiagnosticItem {
  severity: 'error' | 'warning' | 'note';
  category: string;
  code: string;
  file: string;
  firmware_rel_path?: string;
  filename?: string;
  raw_file?: string;
  line?: number | null;
  column?: number | null;
  message: string;
  explanation?: string;
  suggested_fix?: string;
}

export interface CompilerDiagnosticsPayload {
  errors: CompilerDiagnosticItem[];
  warnings: CompilerDiagnosticItem[];
  notes?: CompilerDiagnosticItem[];
  error_count: number;
  warning_count: number;
  total_count: number;
  summary: string;
  fix_prompt_snippet?: string;
}

export interface PyocdProbeItem {
  unique_id: string;
  description: string;
  vendor_name?: string;
  product_name?: string;
}

export interface PyocdFirmwareImageInfo {
  abs_path: string;
  rel_path: string;
  name: string;
  ext: string;
  size_bytes: number;
  mtime?: number;
}

export interface PyocdDoctorResult {
  success: boolean;
  platform: string;
  pyocd_available: boolean;
  pyocd_version?: string;
  install_cmd?: string;
  arm_gcc_available?: boolean;
  nm_available?: boolean;
  probes: PyocdProbeItem[];
  probe_count: number;
  probe_error?: string;
  target_info: {
    mcu_raw: string;
    target: string;
    pack_hint?: string;
    source?: string;
  };
  latest_image?: PyocdFirmwareImageInfo | null;
  latest_elf?: PyocdFirmwareImageInfo | null;
  active_debug_sessions?: string[];
  ready_to_flash?: boolean;
  hints?: string[];
}

export interface PyocdActionResult {
  success: boolean;
  needs_confirmation?: boolean;
  pyocd_available?: boolean;
  action?: string;
  target?: string;
  probe_id?: string;
  message?: string;
  error?: string;
  install_cmd?: string;
  pack_hint?: string;
  elapsed_sec?: number;
  core?: Record<string, string>;
  registers?: Record<string, string>;
  fault_registers?: Record<string, string>;
  address?: string;
  symbol?: string;
  length?: number;
  hex?: string;
  hexdump?: string;
  rtt_cb_address?: string;
  channel?: number;
  bytes_read?: number;
  text?: string;
}

export interface FirmwareSimResult {
  success: boolean;
  real_user_source?: boolean;
  project_name?: string;
  stimulus?: {
    adc_mv: number;
    temp_c: number;
    vbat_mv: number;
    button_pressed: boolean;
    ticks: number;
  };
  fsm?: {
    state: string;
    label: string;
    color?: string;
    description?: string;
  };
  host_sandbox?: {
    compiled: boolean;
    real_user_source?: boolean;
    compiler?: string;
    elapsed_ms?: number;
    final_state?: string;
    uart_log?: string[];
    error?: string;
  };
  pin_waveforms?: Array<{
    pin: string;
    net_name: string;
    function: string;
    macro?: string;
    role?: string;
    level?: string;
    active?: boolean;
    waveform?: string;
    samples?: number[];
  }>;
}

export interface CopilotToolTraceItem {
  call_id: string;
  tool: string;
  label: string;
  status: 'running' | 'done' | 'error';
  summary?: string;
  detail?: string;
  output?: string;
}

export interface CopilotTokenUsage {
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens?: number;
  thinking_tokens?: number;
  total_tokens: number;
  total_tokens_display?: string;
  weighted_tokens?: number;
  weighted_tokens_display?: string;
  weight_multiplier?: number;
  latency_ms?: number;
  llm_calls?: number;
  engine_type?: string;
  session_reused?: boolean;
}

export interface BoardRuleFinding {
  previous?: { status: string; text: string };
  title: string; source: string; status: string; text: string; nets: string[];
  diagram?: {
    bounds: [number, number, number, number]; y_up: boolean; truncated: boolean;
    paths: Array<{ kind: string; net?: string; layer?: string; xy: Array<[number, number]> }>;
    marks: Array<{ label: string; layer?: string; xy: [number, number]; pad?: boolean }>;
  } | null;
}

export interface CopilotApprovalProposal {
  book_findings?: BoardRuleFinding[];
  pro_review?: boolean;
  approval_label?: string;
  title: string;
  summary: string;
  mcu_model: string;
  mcu_package: string;
  layers: number;
  stackup_code?: string;
  width_mm: number;
  height_mm: number;
  thickness_mm?: number;
  input_power?: string;
  operating_voltage?: string;
  peripherals?: string[];
  pinout_count: number;
  pinout_preview?: Array<{
    pin?: string;
    net_name?: string;
    function?: string;
    description?: string;
  }>;
  key_components?: Array<{
    ref: string;
    value: string;
    package?: string;
    lcsc?: string;
    library_type?: string;
    note?: string;
  }>;
  skill_rules_applied?: string[];
  pinout_check?: {
    valid: boolean;
    errors: string[];
    warnings: string[];
  };
  run_place_and_route?: boolean;
}

export interface CopilotMessage {
  role: 'user' | 'assistant';
  content: string;
  module?: 'pcb' | 'firmware';
  timestamp?: string;
  actions_taken?: string[];
  tool_trace?: CopilotToolTraceItem[];
  changed_files?: string[];
  snapshot_id?: string;
  diff_text?: string;
  engine_type?: string;
  cli_log?: string;
  token_usage?: CopilotTokenUsage;
}

export interface CopilotSessionSummary {
  id: string;
  title: string;
  preview?: string;
  created_at?: string;
  updated_at?: string;
  message_count: number;
  total_tokens?: number;
  engine_type?: string;
  has_cli_session?: boolean;
  is_active?: boolean;
}

export interface PreflightTool {
  id: string;
  name: string;
  status: boolean;
  version?: string;
  desc?: string;
}

export interface PreflightResponse {
  all_ready: boolean;
  tools: PreflightTool[];
  active_llm?: {
    provider_id?: string;
    provider_name?: string;
    model?: string;
    base_url?: string;
  };
  agents?: Record<string, {
    id: string;
    name: string;
    vendor?: string;
    installed?: boolean;
    version?: string;
    description?: string;
  }>;
}

export interface SkillItem {
  id?: string;
  name: string;
  title?: string;
  publisher?: string;
  version?: string;
  description?: string;
  summary?: string;
  enabled?: boolean;
  installed?: boolean;
  category?: string;
  source_site?: string;
  source_url?: string;
  tags?: string[];
  downloads?: string;
  stars?: string;
  has_cheatsheet?: boolean;
  has_patterns?: boolean;
  chapters_count?: number;
}

export interface ExternalSkillSite {
  id: string;
  name: string;
  url: string;
  badge?: string;
  desc?: string;
}

export interface SkillsMarketplaceResponse {
  success?: boolean;
  installed: SkillItem[];
  marketplace: SkillItem[];
  external_sites: ExternalSkillSite[];
}

export interface SkillDetail extends SkillItem {
  skill_md?: string;
  cheatsheet_md?: string;
  patterns_md?: string;
  content?: string;
  markdown?: string;
}

export interface AdminDailyUsageRow {
  date: string;
  username: string;
  plan_tier: 'standard' | 'pro' | string;
  requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  thinking_tokens: number;
  total_tokens: number;
  total_tokens_display: string;
  weighted_tokens: number;
  weighted_tokens_display: string;
  overage_cost_cny: number;
}

export interface AdminUserUsageTotal {
  username: string;
  plan_tier: 'standard' | 'pro' | string;
  requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  thinking_tokens: number;
  total_tokens: number;
  total_tokens_display: string;
  weighted_tokens: number;
  weighted_tokens_display: string;
  overage_cost_cny: number;
  last_active_at: string;
}

export interface AdminProjectDailyUsageRow {
  date: string;
  project_name: string;
  project_dir: string;
  users: string[];
  requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  thinking_tokens: number;
  total_tokens: number;
  total_tokens_display: string;
  weighted_tokens: number;
  weighted_tokens_display: string;
  overage_cost_cny: number;
  running_total_tokens: number;
  running_total_tokens_display: string;
  running_weighted_tokens: number;
  running_weighted_tokens_display: string;
  project_cumulative_total_tokens: number;
  project_cumulative_total_tokens_display: string;
  project_cumulative_weighted_tokens: number;
  project_cumulative_weighted_tokens_display: string;
}

export interface AdminProjectUsageTotal {
  project_name: string;
  project_dir: string;
  users: string[];
  user_count: number;
  active_days: number;
  today_requests: number;
  today_total_tokens: number;
  today_total_tokens_display: string;
  today_weighted_tokens: number;
  today_weighted_tokens_display: string;
  period_requests: number;
  period_total_tokens: number;
  period_total_tokens_display: string;
  period_weighted_tokens: number;
  period_weighted_tokens_display: string;
  cumulative_requests: number;
  cumulative_prompt_tokens: number;
  cumulative_completion_tokens: number;
  cumulative_cached_tokens: number;
  cumulative_thinking_tokens: number;
  cumulative_total_tokens: number;
  cumulative_total_tokens_display: string;
  cumulative_weighted_tokens: number;
  cumulative_weighted_tokens_display: string;
  cumulative_overage_cny: number;
  first_active_at: string;
  last_active_at: string;
}

export interface AdminDailyUsageSummary {
  today_date: string;
  today_requests: number;
  today_raw_tokens: number;
  today_raw_tokens_display: string;
  today_weighted_tokens: number;
  today_weighted_tokens_display: string;
  period_requests: number;
  period_raw_tokens: number;
  period_raw_tokens_display: string;
  period_weighted_tokens: number;
  period_weighted_tokens_display: string;
  period_overage_cny: number;
  active_users: number;
  active_projects?: number;
  total_projects?: number;
  all_time_requests?: number;
  all_time_raw_tokens?: number;
  all_time_raw_tokens_display?: string;
  all_time_weighted_tokens?: number;
  all_time_weighted_tokens_display?: string;
  all_time_overage_cny?: number;
}

export interface AdminDailyUsageResponse {
  success?: boolean;
  days: number;
  today_date: string;
  summary: AdminDailyUsageSummary;
  daily_rows: AdminDailyUsageRow[];
  user_totals: AdminUserUsageTotal[];
  project_daily_rows?: AdminProjectDailyUsageRow[];
  project_totals?: AdminProjectUsageTotal[];
  users: string[];
  projects?: string[];
}

export interface AdminRequestUsageLog {
  id: number;
  username: string;
  plan_tier: string;
  model_tier: string;
  engine_type: string;
  provider_id: string;
  model_name: string;
  task_type: string;
  project_dir: string;
  project_name: string;
  user_prompt: string;
  session_id: string;
  prompt_tokens: number;
  completion_tokens: number;
  cached_tokens: number;
  thinking_tokens: number;
  total_tokens: number;
  total_tokens_display: string;
  weight_multiplier: number;
  weighted_tokens: number;
  weighted_tokens_display: string;
  overage_cost_cny: number;
  latency_ms: number;
  created_at: string;
  date_cn: string;
  time_cn: string;
}

export interface AdminRequestUsageResponse {
  success?: boolean;
  total_count: number;
  limit: number;
  offset: number;
  items: AdminRequestUsageLog[];
}
