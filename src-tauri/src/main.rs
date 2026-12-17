#![windows_subsystem = "windows"]

use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::{
    collections::HashSet,
    io::{BufRead, BufReader, Write},
    path::PathBuf,
    process::{Child, ChildStdin, ChildStdout, Command, Stdio},
    sync::{
        atomic::{AtomicBool, AtomicU64, Ordering},
        Mutex,
    },
};
use tauri::Manager;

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
    },
    Preview {
        revision: u64,
        id: usize,
        size: String,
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
    },
    Delete {
        revision: u64,
        ids: Vec<usize>,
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
}

impl Engine {
    fn start() -> Result<Self, String> {
        let mut child = engine_command()?
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .spawn()
            .map_err(|e| e.to_string())?;
        Ok(Self {
            input: child.stdin.take(),
            output: BufReader::new(child.stdout.take().unwrap()),
            child,
        })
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
    writing: AtomicBool,
    russian: AtomicBool,
}

impl Desktop {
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

impl Index {
    fn search(&self, query: Query) -> Result<Vec<usize>, String> {
        if self.revision != query.revision {
            return Err("Selection expired".into());
        }
        let text = query.text.trim().to_lowercase();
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
    tauri::async_runtime::spawn_blocking(move || {
        let state = app.state::<Desktop>();
        let mut slot = state.engine.lock().unwrap();
        if state.cancelled(&request) {
            return Ok(Value::Null);
        }
        if slot.is_none() {
            *slot = Some(Engine::start()?);
        }
        let writing = matches!(
            request,
            Request::Commit { .. }
                | Request::Draft { .. }
                | Request::Delete { .. }
                | Request::InstallUpdate { .. }
        );
        state.writing.store(writing, Ordering::Release);
        let result = slot
            .as_mut()
            .unwrap()
            .call(&request, || state.cancelled(&request));
        if let Ok(data) = &result {
            if let Some(files) = data["files"].as_array() {
                state.dirty.store(!files.is_empty(), Ordering::Release);
            }
            if let Request::Settings { language, .. } = &request {
                state.russian.store(language == "ru", Ordering::Relaxed);
            } else if matches!(request, Request::Startup) {
                state
                    .russian
                    .store(data["language"] == "ru", Ordering::Relaxed);
            }
        }
        state.writing.store(false, Ordering::Release);
        let mut data = result?;
        if matches!(request, Request::Startup) && state.smoke {
            data["smoke"] = Value::Bool(true);
        }
        if matches!(request, Request::InstallUpdate { .. }) {
            drop(slot);
            app.exit(0);
            return Ok(data);
        }
        if matches!(request, Request::Commit { .. } | Request::Delete { .. }) {
            *state.index.lock().unwrap() = Index {
                revision: data["revision"].as_u64().ok_or("Invalid revision")?,
                entries: Vec::new(),
            };
        } else if matches!(request, Request::Scan { .. }) && !data.is_null() {
            let mut entries = Vec::new();
            for row in data["rows"].as_array().ok_or("Invalid scan")? {
                let mut entry = Entry::deserialize(row).map_err(|e| e.to_string())?;
                entry.name = entry.name.to_lowercase();
                entries.push(entry);
            }
            *state.index.lock().unwrap() = Index {
                revision: data["revision"].as_u64().ok_or("Invalid revision")?,
                entries,
            };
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
            smoke_complete
        ])
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                let state = window.state::<Desktop>();
                let ru = state.russian.load(Ordering::Relaxed);
                if state.writing.load(Ordering::Acquire) {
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
    fn cancel_survives_the_worker_queue_and_only_affects_issued_scans() {
        let desktop = Desktop::default();
        let scan = |scan_id| Request::Scan {
            scan_id,
            path: PathBuf::from("C:/example"),
            folders: false,
            recursive: false,
            refresh: false,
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
