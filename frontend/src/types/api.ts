export type UserRole = 'admin' | 'user';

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
  mechanical?: {
    width_mm?: number;
    height_mm?: number;
    thickness_mm?: number;
    layers?: number;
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
    pcb_files: string[];
    primary_pcb: string;
    sch_files: string[];
    primary_sch: string;
    top_3d_img: string;
    bottom_3d_img: string;
    pcb_2d_svg: string;
    sch_2d_svg: string;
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

export interface FullAuditResult {
  timestamp: string;
  overall_score: number;
  signoff_ready: boolean;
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
    checks?: Array<{ title: string; passed: boolean; detail?: string }>;
  }>;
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

export interface CopilotMessage {
  role: 'user' | 'assistant';
  content: string;
  timestamp?: string;
  actions_taken?: string[];
  changed_files?: string[];
  snapshot_id?: string;
  diff_text?: string;
  engine_type?: string;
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
