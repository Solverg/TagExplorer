//! WebView2 consumes hit tests before the frame sees them. Put a paint-free
//! child over the maximize button so Windows 11 can offer native Snap Layouts.
use super::Panel;
use std::cell::RefCell;
use windows::{
    core::{w, Result},
    Win32::{
        Foundation::{HINSTANCE, HWND, LPARAM, LRESULT, POINT, RECT, WPARAM},
        Graphics::Gdi::PtInRect,
        System::LibraryLoader::GetModuleHandleW,
        UI::{Input::KeyboardAndMouse::*, WindowsAndMessaging::*},
    },
};

struct Target {
    child: HWND,
    window: tauri::WebviewWindow,
    hover: bool,
}

thread_local! {
    static TARGET: RefCell<Option<Target>> = const { RefCell::new(None) };
}

fn highlight(active: bool) {
    TARGET.with_borrow_mut(|slot| {
        if let Some(target) = slot {
            if target.hover != active {
                target.hover = active;
                let _ = target.window.eval(if active {
                    "document.getElementById('maximize')?.classList.add('hover')"
                } else {
                    "document.getElementById('maximize')?.classList.remove('hover')"
                });
            }
        }
    });
}

unsafe extern "system" fn hit_test(hwnd: HWND, msg: u32, wp: WPARAM, lp: LPARAM) -> LRESULT {
    match msg {
        WM_NCHITTEST => return LRESULT(HTMAXBUTTON as isize),
        WM_NCMOUSEMOVE => {
            let _ = TrackMouseEvent(&mut TRACKMOUSEEVENT {
                cbSize: size_of::<TRACKMOUSEEVENT>() as u32,
                hwndTrack: hwnd,
                dwFlags: TME_NONCLIENT | TME_LEAVE,
                dwHoverTime: 0,
            });
            highlight(true);
        }
        WM_NCMOUSELEAVE => highlight(false),
        WM_NCLBUTTONDOWN => {
            SetCapture(hwnd);
            return LRESULT(0);
        }
        WM_LBUTTONUP if GetCapture() == hwnd => {
            let _ = ReleaseCapture();
            let pt = POINT {
                x: lp.0 as i16 as i32,
                y: (lp.0 >> 16) as i16 as i32,
            };
            let mut rect = RECT::default();
            if GetClientRect(hwnd, &mut rect).is_ok() && PtInRect(&rect, pt).as_bool() {
                if let Ok(parent) = GetParent(hwnd) {
                    let command = if IsZoomed(parent).as_bool() {
                        SC_RESTORE
                    } else {
                        SC_MAXIMIZE
                    };
                    let _ = PostMessageW(
                        Some(parent),
                        WM_SYSCOMMAND,
                        WPARAM(command as usize),
                        LPARAM(0),
                    );
                }
            }
            return LRESULT(0);
        }
        _ => {}
    }
    DefWindowProcW(hwnd, msg, wp, lp)
}

fn create(parent: HWND) -> Result<HWND> {
    unsafe {
        let instance = HINSTANCE(GetModuleHandleW(None)?.0);
        let class = w!("TagExplorerSnapButton");
        RegisterClassW(&WNDCLASSW {
            lpszClassName: class,
            hInstance: instance,
            lpfnWndProc: Some(hit_test),
            hCursor: LoadCursorW(None, IDC_ARROW)?,
            ..Default::default()
        });
        CreateWindowExW(
            WS_EX_NOREDIRECTIONBITMAP,
            class,
            None,
            WS_CHILD,
            0,
            0,
            0,
            0,
            Some(parent),
            None,
            Some(instance),
            None,
        )
    }
}

pub fn position(window: &tauri::WebviewWindow, parent: HWND, rect: Option<Panel>) {
    let child = TARGET.with_borrow_mut(|slot| {
        if slot.is_none() && rect.is_some() {
            *slot = create(parent).ok().map(|child| Target {
                child,
                window: window.clone(),
                hover: false,
            });
        }
        slot.as_ref().map(|target| target.child)
    });
    // If the native child cannot be created, the HTML button stays usable.
    let Some(child) = child else { return };
    unsafe {
        if let Some([x, y, r, b, _]) = rect {
            let _ = SetWindowPos(
                child,
                Some(HWND_TOP),
                x,
                y,
                r - x,
                b - y,
                SWP_NOACTIVATE | SWP_SHOWWINDOW,
            );
        } else {
            highlight(false);
            let _ = ShowWindow(child, SW_HIDE);
        }
    }
}

pub fn shutdown() {
    // Windows destroys children automatically with their parent.
    TARGET.with_borrow_mut(|slot| *slot = None);
}
