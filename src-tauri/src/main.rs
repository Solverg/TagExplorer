#![windows_subsystem = "windows"]

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    collections::HashSet,
    io::{BufRead, BufReader, Write},
    path::PathBuf,
    process::{Child, ChildStdin, ChildStdout, Command, Stdio},
    sync::{
        atomic::{AtomicBool, AtomicU64, AtomicUsize, Ordering},
        Arc, Mutex,
    },
};
use tauri::Manager;

#[cfg(windows)]
mod panels;

// Physical client coordinates: left, top, right, bottom, corner radius.
type Panel = [i32; 5];

#[derive(Deserialize)]
struct PanelLayout {
    panels: Vec<Panel>,
    maximize: Option<Panel>,
    blur: bool,
    through: bool,
}

#[tauri::command]
fn sync_panels(window: tauri::WebviewWindow, layout: PanelLayout) -> Result<bool, String> {
    #[cfg(windows)]
    {
        panels::sync(window, layout)
    }
    #[cfg(not(windows))]
    {
        let _ = (window, layout);
        Ok(false)
    }
}

#[derive(Serialize, Deserialize)]
struct RepairChoice {
    row: usize,
    action: String,
    target: Option<usize>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum MigrationGoal {
    Before,
    After,
}

#[derive(Serialize, Deserialize)]
#[serde(tag = "action", rename_all = "snake_case")]
enum Request {
    Startup,
    Settings {
        theme: String,
        language: String,
        front: bool,
    },
    Icon {
        tag: String,
        symbol: String,
    },
    Scan {
        scan_id: u64,
        path: PathBuf,
        folders: bool,
        recursive: bool,
        refresh: bool,
        #[serde(default)]
        metadata: bool,
        #[serde(default)]
        background: bool,
        #[serde(default)]
        live: bool,
        #[serde(default)]
        pinned: Vec<String>,
        #[serde(default)]
        revision: u64,
        #[serde(default)]
        retain: Vec<usize>,
    },
    FinishScan {
        scan_id: u64,
        accept: bool,
    },
    MetadataStep {
        revision: u64,
    },
    Preview {
        revision: u64,
        id: usize,
        size: String,
    },
    CheckMetadata {
        revision: u64,
    },
    ReviewMigration {
        revision: u64,
    },
    ResolveMigration {
        revision: u64,
        plan_id: u64,
        goal: MigrationGoal,
    },
    PrepareRepair {
        revision: u64,
        check_id: u64,
        choices: Vec<RepairChoice>,
    },
    Review {
        revision: u64,
        mode: String,
        ids: Vec<usize>,
        name: String,
        add: Vec<String>,
        remove: Vec<String>,
    },
    Commit {
        revision: u64,
        plan_id: u64,
        checked: Vec<usize>,
    },
    Draft {
        revision: u64,
        op: String,
        ids: Vec<usize>,
        tag: String,
        plan_id: Option<u64>,
        #[serde(default)]
        delta: bool,
    },
    PrepareDelete {
        revision: u64,
        ids: Vec<usize>,
    },
    Delete {
        revision: u64,
        delete_id: u64,
    },
    Shell {
        revision: u64,
        id: usize,
        reveal: bool,
        confirmed: bool,
    },
    CheckUpdate,
    DownloadUpdate {
        tag: String,
    },
    UpdateStatus,
    CancelUpdate,
    InstallUpdate {
        tag: String,
    },
}

fn engine_command() -> Result<Command, String> {
    let binary = std::env::current_exe()
        .map_err(|e| e.to_string())?
        .with_file_name("TagExplorerEngine.exe");
    let mut command = if binary.is_file() {
        Command::new(binary)
    } else {
        #[cfg(not(debug_assertions))]
        return Err("TagExplorerEngine.exe is missing. Reinstall TagExplorer.".into());
        #[cfg(debug_assertions)]
        {
            let root = PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("..");
            let python = [
                ".venv/Scripts/python.exe",
                ".codex-python/release-venv/Scripts/python.exe",
            ]
            .iter()
            .map(|p| root.join(p))
            .find(|p| p.is_file())
            .ok_or("Set up the TagExplorer Python environment first.")?;
            let mut cmd = Command::new(python);
            cmd.current_dir(&root).arg(root.join("desktop_engine.py"));
            cmd
        }
    };
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x08000000); // CREATE_NO_WINDOW
    }
    command
        .env("PYINSTALLER_RESET_ENVIRONMENT", "1")
        .env("PYTHONUTF8", "1")
        .env("OPENCV_LOG_LEVEL", "ERROR")
        .env("OPENCV_FFMPEG_LOGLEVEL", "-8");
    Ok(command)
}

struct Engine {
    child: Child,
    input: Option<ChildStdin>,
    output: BufReader<ChildStdout>,
    staged: Option<(u64, Index)>,
}

impl Engine {
    fn start() -> Result<Self, String> {
        let mut child = engine_command()?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .map_err(|e| e.to_string())?;
        Ok(Self {
            staged: None,
            input: child.stdin.take(),
            output: BufReader::new(child.stdout.take().unwrap()),
            child,
        })
    }

    fn finish_scan(&mut self, id: u64, accept: bool) -> Result<Option<Index>, String> {
        if self.staged.as_ref().map(|(scan_id, _)| *scan_id) != Some(id) {
            return Err("Selection expired".into());
        }
        self.call(
            &Request::FinishScan {
                scan_id: id,
                accept,
            },
            || false,
        )?;
        let (_, index) = self.staged.take().unwrap();
        Ok(accept.then_some(index))
    }

    fn call(&mut self, request: &Request, cancelled: impl Fn() -> bool) -> Result<Value, String> {
        let input = self.input.as_mut().unwrap();
        let io_error = |e: std::io::Error| format!("TagExplorer engine: {e}");
        let data = serde_json::to_string(request).map_err(|e| e.to_string())?;
        writeln!(input, "{data}").map_err(io_error)?;
        loop {
            let mut line = String::new();
            if self.output.read_line(&mut line).map_err(io_error)? == 0 {
                return Err("TagExplorer engine stopped. Restart TagExplorer.".into());
            }
            let mut reply: Value = serde_json::from_str(&line).map_err(|e| e.to_string())?;
            if reply["progress"] == true {
                let control = if cancelled() { "cancel" } else { "continue" };
                writeln!(input, "{control}").map_err(io_error)?;
            } else if let Some(message) = reply["error"].as_str() {
                return Err(message.to_owned());
            } else {
                return Ok(reply["ok"].take());
            }
        }
    }
}

impl Drop for Engine {
    fn drop(&mut self) {
        // EOF allows outstanding file operations to finish and SQLCipher to close.
        drop(self.input.take());
        let _ = self.child.wait();
    }
}

#[derive(Default)]
struct Desktop {
    smoke: bool,
    engine: Mutex<Option<Engine>>,
    index: Mutex<Index>,
    cancelled_through: AtomicU64,
    dirty: AtomicBool,
    writes: Arc<AtomicUsize>,
    russian: AtomicBool,
}

// The guard travels with the blocking job, even if its WebView future is dropped.
struct PendingWrite(Arc<AtomicUsize>);

impl Drop for PendingWrite {
    fn drop(&mut self) {
        self.0.fetch_sub(1, Ordering::Release);
    }
}

impl Desktop {
    fn reserve_write(&self, request: &Request) -> Option<PendingWrite> {
        match request {
            Request::Commit { .. }
            | Request::MetadataStep { .. }
            | Request::ResolveMigration { .. }
            | Request::Draft { .. }
            | Request::Delete { .. }
            | Request::InstallUpdate { .. } => {
                self.writes.fetch_add(1, Ordering::AcqRel);
                Some(PendingWrite(Arc::clone(&self.writes)))
            }
            _ => None,
        }
    }

    fn writing(&self) -> bool {
        self.writes.load(Ordering::Acquire) != 0
    }

    // IDs are assigned before entering the worker queue. A late cancel for an
    // older scan must neither reset a newer cancellation nor stop a later scan.
    fn cancel_scan(&self, id: u64) {
        self.cancelled_through.fetch_max(id, Ordering::AcqRel);
    }

    fn cancelled(&self, request: &Request) -> bool {
        matches!(request, Request::Scan { scan_id, .. }
            if *scan_id <= self.cancelled_through.load(Ordering::Acquire))
    }
}

#[derive(Default)]
struct Index {
    revision: u64,
    entries: Vec<Entry>,
}

#[derive(Deserialize)]
struct Entry {
    id: usize,
    name: String,
    kind: String,
    tags: Vec<String>,
    size: u64,
    modified: f64,
}

#[derive(Deserialize, Default)]
struct Query {
    revision: u64,
    include: HashSet<String>,
    exclude: HashSet<String>,
    types: HashSet<String>,
    all: bool,
    text: String,
    sort: String,
    descending: bool,
}

fn search_key(value: &str) -> String {
    // A substring can end at a sigma that is non-final in the full filename.
    value
        .chars()
        .flat_map(char::to_lowercase)
        .map(|c| if c == 'ς' { 'σ' } else { c })
        .collect()
}

impl Index {
    fn update_tags(&mut self, revision: u64, data: &Value) -> Result<(), String> {
        if self.revision != revision {
            return Err("Selection expired".into());
        }
        for update in data["updates"]
            .as_array()
            .ok_or("Invalid metadata update")?
        {
            let id = usize::deserialize(&update["id"]).map_err(|e| e.to_string())?;
            let entry = self.entries.get_mut(id).ok_or("Invalid row")?;
            entry.tags = Vec::deserialize(&update["tags"]).map_err(|e| e.to_string())?;
        }
        Ok(())
    }

    fn search(&self, query: Query) -> Result<Vec<usize>, String> {
        if self.revision != query.revision {
            return Err("Selection expired".into());
        }
        let text = search_key(query.text.trim());
        let mut matches: Vec<_> = self
            .entries
            .iter()
            .filter(|item| {
                (query.types.is_empty() || query.types.contains(&item.kind))
                    && !item.tags.iter().any(|tag| query.exclude.contains(tag))
                    && (query.include.is_empty()
                        || if query.all {
                            query.include.iter().all(|tag| item.tags.contains(tag))
                        } else {
                            item.tags.iter().any(|tag| query.include.contains(tag))
                        })
                    && (text.is_empty() || item.name.contains(&text))
            })
            .collect();
        matches.sort_by(|a, b| {
            let order = match query.sort.as_str() {
                "modified" => a.modified.total_cmp(&b.modified),
                "size" => a.size.cmp(&b.size),
                _ => a.name.cmp(&b.name),
            }
            .then_with(|| a.name.cmp(&b.name));
            if query.descending {
                order.reverse()
            } else {
                order
            }
        });
        Ok(matches.iter().map(|entry| entry.id).collect())
    }
}

#[tauri::command]
async fn search(app: tauri::AppHandle, query: Query) -> Result<Vec<usize>, String> {
    tauri::async_runtime::spawn_blocking(move || {
        app.state::<Desktop>().index.lock().unwrap().search(query)
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
async fn pick_folder() -> Option<PathBuf> {
    rfd::AsyncFileDialog::new()
        .pick_folder()
        .await
        .map(|f| f.path().to_owned())
}

#[tauri::command]
fn cancel_scan(state: tauri::State<'_, Desktop>, scan_id: u64) {
    state.cancel_scan(scan_id);
}

#[tauri::command]
async fn request(app: tauri::AppHandle, request: Request) -> Result<Value, String> {
    // Protect the entire wait for a worker and the engine, not just the IPC call.
    let write = app.state::<Desktop>().reserve_write(&request);
    tauri::async_runtime::spawn_blocking(move || {
        let _write = write;
        let state = app.state::<Desktop>();
        let mut slot = state.engine.lock().unwrap();
        if state.cancelled(&request) {
            return Ok(Value::Null);
        }
        if slot.is_none() {
            *slot = Some(Engine::start()?);
        }
        let engine = slot.as_mut().unwrap();
        if let Request::FinishScan { scan_id, accept } = &request {
            if let Some(index) = engine.finish_scan(*scan_id, *accept)? {
                *state.index.lock().unwrap() = index;
            }
            return Ok(Value::Null);
        }
        if matches!(request, Request::Startup | Request::Scan { .. }) {
            engine.staged = None;
        }
        let result = engine.call(&request, || state.cancelled(&request));
        if let Ok(data) = &result {
            if let Some(total) = data["total"].as_u64() {
                state.dirty.store(total != 0, Ordering::Release);
            }
            if let Request::Settings { language, .. } = &request {
                state.russian.store(language == "ru", Ordering::Relaxed);
            } else if matches!(request, Request::Startup) {
                state
                    .russian
                    .store(data["language"] == "ru", Ordering::Relaxed);
            }
        }
        let mut data = result?;
        if matches!(request, Request::Startup) && state.smoke {
            data["smoke"] = Value::Bool(true);
        }
        if matches!(request, Request::InstallUpdate { .. }) {
            drop(slot);
            app.exit(0);
            return Ok(data);
        }
        if matches!(
            request,
            Request::Commit { .. } | Request::Delete { .. } | Request::ResolveMigration { .. }
        ) {
            engine.staged = None;
            *state.index.lock().unwrap() = Index {
                revision: data["revision"].as_u64().ok_or("Invalid revision")?,
                entries: Vec::new(),
            };
        } else if let Request::MetadataStep { revision } = request {
            state.index.lock().unwrap().update_tags(revision, &data)?;
        } else if let Request::Scan { scan_id, .. } = request {
            if data.is_null() || data["unavailable"] == true {
                return Ok(data);
            }
            let mut entries = Vec::new();
            for row in data["rows"].as_array().ok_or("Invalid scan")? {
                let mut entry = Entry::deserialize(row).map_err(|e| e.to_string())?;
                entry.name = search_key(&entry.name);
                entries.push(entry);
            }
            let index = Index {
                revision: data["revision"].as_u64().ok_or("Invalid revision")?,
                entries,
            };
            engine.staged = Some((scan_id, index));
        }
        Ok(data)
    })
    .await
    .map_err(|e| e.to_string())?
}

#[tauri::command]
fn smoke_complete(app: tauri::AppHandle, passed: bool) {
    if app.state::<Desktop>().smoke {
        app.exit(if passed { 0 } else { 1 });
    }
}

fn main() {
    if std::env::args().any(|s| s == "--healthcheck") {
        let valid = tauri::webview_version().is_ok()
            && engine_command()
                .and_then(|mut cmd| cmd.arg("--healthcheck").status().map_err(|e| e.to_string()))
                .is_ok_and(|status| status.success());
        std::process::exit(if valid { 0 } else { 1 });
    }
    let smoke = std::env::args().any(|s| s == "--ui-smoke");
    tauri::Builder::default()
        .manage(Desktop {
            smoke,
            ..Desktop::default()
        })
        .setup(move |app| {
            if !smoke {
                app.get_webview_window("main").unwrap().show()?;
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            request,
            search,
            pick_folder,
            cancel_scan,
            sync_panels,
            smoke_complete
        ])
        .on_window_event(|window, event| {
            #[cfg(windows)]
            if matches!(event, tauri::WindowEvent::Destroyed) {
                panels::shutdown();
            }
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                let state = window.state::<Desktop>();
                let ru = state.russian.load(Ordering::Relaxed);
                if state.writing() {
                    api.prevent_close();
                    return;
                }
                if state.dirty.load(Ordering::Acquire) {
                    let answer = rfd::MessageDialog::new()
                        .set_title("TagExplorer")
                        .set_description(if ru {
                            "Закрыть и сбросить несохранённые теги?"
                        } else {
                            "Discard pending tags and close?"
                        })
                        .set_buttons(rfd::MessageButtons::YesNo)
                        .show();
                    if answer != rfd::MessageDialogResult::Yes {
                        api.prevent_close();
                        return;
                    }
                }
                state.cancel_scan(u64::MAX);
            }
        })
        .build(tauri::generate_context!())
        .expect("TagExplorer")
        .run(|app, event| {
            if matches!(event, tauri::RunEvent::Exit) {
                let state = app.state::<Desktop>();
                state.cancel_scan(u64::MAX);
                state.engine.lock().unwrap().take();
            }
        });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn background_tags_only_update_the_accepted_search_index() {
        let mut index = Index {
            revision: 2,
            entries: vec![serde_json::from_value(serde_json::json!({
                "id":0,"name":"a","kind":"image","size":1,"modified":0,"tags":[]
            }))
            .unwrap()],
        };
        let data = serde_json::json!({"updates":[{"id":0,"tags":["Лето"]}]});
        assert!(index.update_tags(1, &data).is_err());
        assert!(index.entries[0].tags.is_empty());
        index.update_tags(2, &data).unwrap();
        let query = Query {
            revision: 2,
            include: HashSet::from(["Лето".to_string()]),
            ..Default::default()
        };
        assert_eq!(index.search(query).unwrap(), [0]);
        let request = Request::MetadataStep { revision: 2 };
        assert!(Desktop::default().reserve_write(&request).is_some());
        assert_eq!(
            serde_json::to_value(request).unwrap()["action"],
            "metadata_step"
        );
    }

    #[test]
    fn switching_storage_is_a_scan_with_revision_bound_row_ids() {
        let mut data = serde_json::json!({
            "action":"scan", "scan_id":8, "revision":7, "path":"C:/example",
            "folders":false, "recursive":true, "refresh":false, "metadata":true, "retain":[2,0]
        });
        let request: Request = serde_json::from_value(data.clone()).unwrap();
        assert!(Desktop::default().reserve_write(&request).is_none());
        let forwarded = serde_json::to_value(&request).unwrap();
        assert_eq!(forwarded["revision"], 7);
        assert_eq!(forwarded["retain"], data["retain"]);
        data["retain"][0] = "C:/example/other".into();
        assert!(serde_json::from_value::<Request>(data).is_err());
    }

    #[test]
    fn migration_recovery_is_a_guarded_write_with_two_choices() {
        let desktop = Desktop::default();
        let mut data = serde_json::json!({
            "action":"resolve_migration", "revision":4, "plan_id":7, "goal":"before"
        });
        for goal in ["before", "after"] {
            data["goal"] = goal.into();
            let request: Request = serde_json::from_value(data.clone()).unwrap();
            let _guard = desktop.reserve_write(&request).unwrap();
            assert!(desktop.writing());
        }
        assert!(!desktop.writing());
        data["goal"] = "erase".into();
        assert!(serde_json::from_value::<Request>(data).is_err());
    }

    #[test]
    fn metadata_repairs_only_pass_numeric_destinations_to_the_engine() {
        let mut data = serde_json::json!({
            "action":"prepare_repair","revision":1,"check_id":2,
            "choices":[{"row":0,"action":"bind","target":4,"path":"ignored"}]
        });
        let request: Request = serde_json::from_value(data.clone()).unwrap();
        let forwarded = serde_json::to_value(&request).unwrap();
        assert!(forwarded["choices"][0].get("path").is_none());
        assert_eq!(forwarded["choices"][0]["target"], 4);
        data["choices"][0]["target"] = "../other".into();
        assert!(serde_json::from_value::<Request>(data).is_err());
    }

    #[test]
    fn queued_writes_guard_close_until_the_last_job_exits() {
        let desktop = Desktop::default();
        let preview = desktop.engine.lock().unwrap();
        assert!(desktop.reserve_write(&Request::Startup).is_none());
        assert!(!desktop.writing());
        let draft = Request::Draft {
            revision: 1,
            op: "add".into(),
            ids: vec![0],
            tag: "alpha".into(),
            plan_id: None,
            delta: true,
        };
        let first = desktop.reserve_write(&draft).unwrap();
        let second = desktop.reserve_write(&draft).unwrap();
        assert!(desktop.writing());
        drop(preview);
        drop(first);
        assert!(desktop.writing());
        drop(second);
        assert!(!desktop.writing());
    }

    #[test]
    fn search_finds_greek_prefix_with_either_form_of_sigma() {
        let index = Index {
            revision: 1,
            entries: vec![Entry {
                id: 7,
                name: search_key("ΟΣΑ.txt"),
                kind: "document".into(),
                tags: vec![],
                size: 0,
                modified: 0.,
            }],
        };
        for text in ["ΟΣ", "ος", "οσ", "ΟΣΑ"] {
            let query = Query {
                revision: 1,
                text: text.into(),
                ..Default::default()
            };
            assert_eq!(index.search(query).unwrap(), [7]);
        }
    }

    #[test]
    fn cancel_survives_the_worker_queue_and_only_affects_issued_scans() {
        let desktop = Desktop::default();
        let scan = |scan_id| Request::Scan {
            scan_id,
            path: PathBuf::from("C:/example"),
            folders: false,
            recursive: false,
            refresh: false,
            metadata: false,
            background: false,
            live: false,
            pinned: vec![],
            revision: 0,
            retain: vec![],
        };
        let preview = desktop.engine.lock().unwrap();
        desktop.cancel_scan(8);
        desktop.cancel_scan(7);
        drop(preview);
        assert!(desktop.cancelled(&scan(8)));
        assert!(!desktop.cancelled(&scan(9)));
        assert!(!desktop.cancelled(&Request::Startup));
        desktop.cancel_scan(u64::MAX);
        assert!(desktop.cancelled(&scan(9)));
    }

    #[test]
    fn large_metadata_index_filters_clean_names_by_exact_tags() {
        let index = Index {
            revision: 1,
            entries: (0..10_000)
                .map(|id| Entry {
                    id,
                    name: format!("file-{id:05}.bin"),
                    kind: "other".into(),
                    tags: vec!["Общий".into(), format!("Тег-{}", id % 3_000)],
                    size: id as u64,
                    modified: 0.,
                })
                .collect(),
        };
        let query = Query {
            revision: 1,
            include: HashSet::from(["Тег-1".into(), "Общий".into()]),
            all: true,
            ..Default::default()
        };
        assert_eq!(index.search(query).unwrap(), [1, 3001, 6001, 9001]);
        let query = Query {
            revision: 1,
            exclude: HashSet::from(["Тег-1".into()]),
            ..Default::default()
        };
        assert_eq!(index.search(query).unwrap().len(), 9996);
    }

    #[test]
    fn filtering_and_sorting_keep_original_ids() {
        let entries = [
            ("а [x][y]", vec!["x", "y"]),
            ("б [y]", vec!["y"]),
            ("в", vec![]),
        ]
        .into_iter()
        .enumerate()
        .map(|(id, (name, tags))| Entry {
            id,
            name: name.into(),
            kind: "image".into(),
            tags: tags.into_iter().map(String::from).collect(),
            size: id as u64,
            modified: 0.,
        })
        .collect();
        let index = Index {
            revision: 3,
            entries,
        };
        let mut query = Query {
            revision: 3,
            ..Default::default()
        };
        query.include.extend(["x".into(), "y".into()]);
        query.all = true;
        assert_eq!(index.search(query).unwrap(), [0]);
        let mut query = Query {
            revision: 3,
            descending: true,
            sort: "size".into(),
            ..Default::default()
        };
        query.exclude.insert("x".into());
        assert_eq!(index.search(query).unwrap(), [2, 1]);
        assert!(index.search(Query::default()).is_err());
    }
}
