// Prevents additional console window on Windows in release, DO NOT REMOVE!!
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::Serialize;
use std::fs::{self, File};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;

#[derive(Serialize)]
struct LcedaProbeResult {
    bridge_protocol: String, // "native_cli" | "api_gateway" | "none"
    cli_ready: bool,
    api_gateway_ready: bool,
    api_gateway_url: String,
    lceda_bin: String,
    lceda_version: String,
    desktop_app_installed: bool,
    os: String,
    doctor_output: String,
}

#[derive(Serialize)]
struct CliExecResult {
    success: bool,
    exit_code: i32,
    stdout: String,
    stderr: String,
}

fn find_lceda_cli_binary() -> Option<String> {
    let candidates: Vec<&str> = if cfg!(target_os = "windows") {
        vec!["lceda-pro.exe", "easyeda-pro.exe", "lceda-pro"]
    } else {
        vec![
            "lceda-pro",
            "easyeda-pro",
            "/usr/local/bin/lceda-pro",
            "/opt/homebrew/bin/lceda-pro",
        ]
    };
    for bin in candidates {
        if Path::new(bin).is_file() {
            return Some(bin.to_string());
        }
        let check = Command::new(if cfg!(target_os = "windows") { "where" } else { "which" })
            .arg(bin)
            .output();
        if let Ok(out) = check {
            if out.status.success() {
                let resolved = String::from_utf8_lossy(&out.stdout)
                    .lines()
                    .next()
                    .unwrap_or("")
                    .trim()
                    .to_string();
                if !resolved.is_empty() {
                    return Some(resolved);
                }
            }
        }
    }
    None
}

fn check_api_gateway_alive(gateway_url: &str) -> bool {
    let client = match reqwest::blocking::Client::builder()
        .timeout(Duration::from_millis(1200))
        .no_proxy()
        .build()
    {
        Ok(c) => c,
        Err(_) => return false,
    };
    let url = format!("{}/health", gateway_url.trim_end_matches('/'));
    match client.get(&url).send() {
        Ok(resp) => resp.status().as_u16() < 500,
        Err(_) => false,
    }
}

/// 探测本机嘉立创 EDA 专业版双协议桥接状态：
///   1. V4.1.60+ 原生 lceda-pro CLI (bridge_protocol = "native_cli")
///   2. V3.x 官方 Run API Gateway 本地扩展 (bridge_protocol = "api_gateway")
#[tauri::command]
fn detect_lceda_cli(gateway_url: Option<String>) -> LcedaProbeResult {
    let os_name = std::env::consts::OS.to_string();
    let gw_url = gateway_url
        .filter(|s| !s.trim().is_empty())
        .unwrap_or_else(|| "http://127.0.0.1:18666".to_string());
    let app_installed = if cfg!(target_os = "macos") {
        Path::new("/Applications/嘉立创EDA(专业版).app").exists()
    } else if cfg!(target_os = "windows") {
        Path::new("C:\\Program Files\\LCEDA-Pro\\lceda-pro.exe").exists()
    } else {
        false
    };

    let gw_ready = check_api_gateway_alive(&gw_url);

    if let Some(bin) = find_lceda_cli_binary() {
        let out = Command::new(&bin).arg("doctor").output();
        match out {
            Ok(o) => {
                let stdout = String::from_utf8_lossy(&o.stdout).to_string();
                let stderr = String::from_utf8_lossy(&o.stderr).to_string();
                let combined = if stdout.trim().is_empty() { stderr } else { stdout };
                let ok = o.status.success();
                return LcedaProbeResult {
                    bridge_protocol: if ok {
                        "native_cli".to_string()
                    } else if gw_ready {
                        "api_gateway".to_string()
                    } else {
                        "none".to_string()
                    },
                    cli_ready: ok,
                    api_gateway_ready: gw_ready,
                    api_gateway_url: gw_url,
                    lceda_bin: bin,
                    lceda_version: "4.1+".to_string(),
                    desktop_app_installed: true,
                    os: os_name,
                    doctor_output: combined.chars().take(500).collect(),
                };
            }
            Err(e) => {
                return LcedaProbeResult {
                    bridge_protocol: if gw_ready { "api_gateway".to_string() } else { "none".to_string() },
                    cli_ready: false,
                    api_gateway_ready: gw_ready,
                    api_gateway_url: gw_url,
                    lceda_bin: bin,
                    lceda_version: "".to_string(),
                    desktop_app_installed: app_installed,
                    os: os_name,
                    doctor_output: format!("执行 lceda-pro doctor 失败: {}", e),
                };
            }
        }
    }

    LcedaProbeResult {
        bridge_protocol: if gw_ready { "api_gateway".to_string() } else { "none".to_string() },
        cli_ready: false,
        api_gateway_ready: gw_ready,
        api_gateway_url: gw_url,
        lceda_bin: "".to_string(),
        lceda_version: if app_installed { "3.x".to_string() } else { "".to_string() },
        desktop_app_installed: app_installed,
        os: os_name,
        doctor_output: if gw_ready {
            "已检测到嘉立创 EDA V3.x Run API Gateway 本地扩展网关".to_string()
        } else {
            "未检测到 lceda-pro CLI（V4.1.60+）或 Run API Gateway 扩展，将自动使用云端回退引擎".to_string()
        },
    }
}

/// 承接云端下发的白名单原生 lceda-pro CLI 子命令 (`doctor` / `sessions` / `open` / `invoke` / `export`)
#[tauri::command]
fn run_lceda_cli_command(subcommand: String, args: Vec<String>) -> Result<CliExecResult, String> {
    let allowed = ["doctor", "sessions", "open", "invoke", "export"];
    if !allowed.contains(&subcommand.as_str()) {
        return Err(format!("安全策略拦截：不支持的 lceda-pro 子命令 '{}'", subcommand));
    }
    let bin = find_lceda_cli_binary()
        .ok_or_else(|| "本机未找到 lceda-pro 可执行文件，请升级嘉立创 EDA 专业版至 V4.1.60+".to_string())?;

    let output = Command::new(&bin)
        .arg(&subcommand)
        .args(&args)
        .output()
        .map_err(|e| format!("调用 lceda-pro 失败: {}", e))?;

    Ok(CliExecResult {
        success: output.status.success(),
        exit_code: output.status.code().unwrap_or(-1),
        stdout: String::from_utf8_lossy(&output.stdout).to_string(),
        stderr: String::from_utf8_lossy(&output.stderr).to_string(),
    })
}

/// 兼容嘉立创 EDA 专业版 V3.x Run API Gateway 扩展：将云端生成的 eda.* JS 脚本本地转发给 127.0.0.1 网关
#[tauri::command]
fn run_api_gateway_script(gateway_url: String, code: String, stage: String) -> Result<CliExecResult, String> {
    let clean_base = gateway_url.trim().trim_end_matches('/');
    if !(clean_base.starts_with("http://127.0.0.1") || clean_base.starts_with("http://localhost")) {
        return Err("安全策略拦截：Run API Gateway 仅允许调用本机回环地址 (127.0.0.1 / localhost)".to_string());
    }
    let client = reqwest::blocking::Client::builder()
        .timeout(Duration::from_secs(20))
        .no_proxy()
        .build()
        .map_err(|e| format!("初始化本地 HTTP 客户端失败: {}", e))?;

    let payload = serde_json::json!({ "code": code, "stage": stage });
    let resp = client
        .post(format!("{}/api/run", clean_base))
        .json(&payload)
        .send()
        .map_err(|e| format!("连接 Run API Gateway 失败: {}", e))?;
    let status = resp.status();
    let body = resp.text().unwrap_or_default();

    Ok(CliExecResult {
        success: status.is_success(),
        exit_code: if status.is_success() { 0 } else { status.as_u16() as i32 },
        stdout: body,
        stderr: String::new(),
    })
}

/// 同步云端工程 ZIP 包到客户本机 `~/TurboPCB-Projects/<projectName>` 并唤起嘉立创 EDA 专业版或文件管理器
#[tauri::command]
fn sync_and_open_local_tool(
    action: String,
    download_url: String,
    auth_token: String,
    project_name: String,
) -> Result<String, String> {
    let home_dir = dirs::home_dir().ok_or_else(|| "无法获取当前系统用户主目录".to_string())?;
    let base_workspace = home_dir.join("TurboPCB-Projects");
    fs::create_dir_all(&base_workspace).map_err(|e| format!("创建本地同步目录失败: {}", e))?;

    let clean_stem = project_name
        .trim_end_matches(".zip")
        .trim_end_matches("_EasyEDA_Pro_Project")
        .trim_end_matches("_Full_Release_Bundle")
        .to_string();
    let local_proj_dir = base_workspace.join(&clean_stem);
    fs::create_dir_all(&local_proj_dir).map_err(|e| format!("创建工程文件夹失败: {}", e))?;

    if !download_url.is_empty() && (download_url.starts_with("http://") || download_url.starts_with("https://")) {
        let client = reqwest::blocking::Client::new();
        let mut req = client.get(&download_url).header("X-Cloud-Mode", "1");
        if !auth_token.is_empty() {
            req = req
                .header("X-Vulcan-Token", &auth_token)
                .header("Authorization", format!("Bearer {}", auth_token));
        }
        let resp = req.send().map_err(|e| format!("下载云端工程包失败: {}", e))?;
        let bytes = resp.bytes().map_err(|e| format!("读取工程包字节流失败: {}", e))?;

        let zip_path = local_proj_dir.join("turbopcb_sync_bundle.zip");
        let mut file = File::create(&zip_path).map_err(|e| format!("写入本地临时 ZIP 失败: {}", e))?;
        file.write_all(&bytes).map_err(|e| format!("保存 ZIP 失败: {}", e))?;

        if let Ok(zf_file) = File::open(&zip_path) {
            if let Ok(mut archive) = zip::ZipArchive::new(zf_file) {
                for i in 0..archive.len() {
                    if let Ok(mut entry) = archive.by_index(i) {
                        let outpath: PathBuf = local_proj_dir.join(entry.mangled_name());
                        if entry.name().ends_with('/') {
                            let _ = fs::create_dir_all(&outpath);
                        } else {
                            if let Some(p) = outpath.parent() {
                                let _ = fs::create_dir_all(p);
                            }
                            if let Ok(mut outfile) = File::create(&outpath) {
                                let _ = std::io::copy(&mut entry, &mut outfile);
                            }
                        }
                    }
                }
            }
        }
    }

    let act = action.to_lowercase();
    #[cfg(target_os = "macos")]
    {
        if act == "lceda" || act == "easyeda" || act == "jlc" {
            let _ = Command::new("open")
                .args(["-a", "/Applications/嘉立创EDA(专业版).app"])
                .spawn();
            let _ = Command::new("open")
                .arg(local_proj_dir.to_str().unwrap_or("."))
                .spawn();
        } else if act == "kicad" {
            let _ = Command::new("open")
                .args(["-a", "/Applications/KiCad/KiCad.app", local_proj_dir.to_str().unwrap_or(".")])
                .spawn();
        } else {
            let _ = Command::new("open")
                .arg(local_proj_dir.to_str().unwrap_or("."))
                .spawn();
        }
    }

    #[cfg(target_os = "windows")]
    {
        let _ = Command::new("explorer")
            .arg(local_proj_dir.to_str().unwrap_or("."))
            .spawn();
    }

    Ok(format!(
        "已同步云端工程至本机目录: {}，并已唤起 {}",
        local_proj_dir.display(),
        act.to_uppercase()
    ))
}

fn main() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![
            detect_lceda_cli,
            run_lceda_cli_command,
            run_api_gateway_script,
            sync_and_open_local_tool
        ])
        .run(tauri::generate_context!())
        .expect("error while running TurboPCB desktop application");
}
