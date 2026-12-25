//! One backdrop per glass surface, behind the WebView but above the desktop.
//! All composition objects belong to the main window's dispatcher thread.
use super::{Panel, PanelLayout};
use std::cell::RefCell;
use windows::{
    core::{Interface, Result as WinResult},
    System::{DispatcherQueue, DispatcherQueueController},
    Win32::{
        Foundation::{HWND, POINT, RECT},
        Graphics::{
            Dwm::{DwmSetWindowAttribute, DWMWA_USE_HOSTBACKDROPBRUSH},
            Gdi::{
                ClientToScreen, CombineRgn, CreateRectRgn, DeleteObject, SetWindowRgn, RGN_DIFF,
                RGN_ERROR,
            },
        },
        System::WinRT::{
            Composition::ICompositorDesktopInterop, CreateDispatcherQueueController,
            DispatcherQueueOptions, DQTAT_COM_NONE, DQTYPE_THREAD_CURRENT,
        },
        UI::WindowsAndMessaging::GetWindowRect,
    },
    UI::{
        Composition::{
            CompositionRoundedRectangleGeometry, Compositor, ContainerVisual,
            Desktop::DesktopWindowTarget, SpriteVisual,
        },
        ViewManagement::UISettings,
    },
};
use windows_numerics::{Vector2, Vector3};

mod snap;

struct Backdrop {
    surfaces: Vec<(SpriteVisual, CompositionRoundedRectangleGeometry)>,
    root: ContainerVisual,
    target: DesktopWindowTarget,
    _compositor: Compositor,
}

impl Backdrop {
    fn new(hwnd: HWND, queue: &mut Option<DispatcherQueueController>) -> WinResult<Self> {
        // Windows 10 rejects this attribute. Keep the opaque GlassKit fallback.
        let enable = 1i32;
        unsafe {
            DwmSetWindowAttribute(
                hwnd,
                DWMWA_USE_HOSTBACKDROPBRUSH,
                (&enable as *const i32).cast(),
                size_of::<i32>() as u32,
            )?;
            if queue.is_none() && DispatcherQueue::GetForCurrentThread().is_err() {
                *queue = Some(CreateDispatcherQueueController(DispatcherQueueOptions {
                    dwSize: size_of::<DispatcherQueueOptions>() as u32,
                    threadType: DQTYPE_THREAD_CURRENT,
                    apartmentType: DQTAT_COM_NONE,
                })?);
            }
        }
        let compositor = Compositor::new()?;
        let interop: ICompositorDesktopInterop = compositor.cast()?;
        let target = unsafe { interop.CreateDesktopWindowTarget(hwnd, false)? };
        let root = compositor.CreateContainerVisual()?;
        target.SetRoot(&root)?;
        let brush = compositor.CreateHostBackdropBrush()?;
        let mut surfaces = Vec::new();
        for _ in 0..4 {
            let visual = compositor.CreateSpriteVisual()?;
            let geometry = compositor.CreateRoundedRectangleGeometry()?;
            visual.SetClip(&compositor.CreateGeometricClipWithGeometry(&geometry)?)?;
            visual.SetBrush(&brush)?;
            root.Children()?.InsertAtTop(&visual)?;
            surfaces.push((visual, geometry));
        }
        Ok(Self {
            surfaces,
            root,
            target,
            _compositor: compositor,
        })
    }

    fn update(&self, panels: &[Panel]) -> WinResult<()> {
        self.root.SetIsVisible(!panels.is_empty())?;
        for (i, (visual, geometry)) in self.surfaces.iter().enumerate() {
            visual.SetIsVisible(i < panels.len())?;
            if let Some(&[x, y, right, bottom, r]) = panels.get(i) {
                let size = Vector2 {
                    X: (right - x) as f32,
                    Y: (bottom - y) as f32,
                };
                visual.SetSize(size)?;
                visual.SetOffset(Vector3 {
                    X: x as f32,
                    Y: y as f32,
                    Z: 0.0,
                })?;
                geometry.SetSize(size)?;
                geometry.SetCornerRadius(Vector2 {
                    X: r as f32,
                    Y: r as f32,
                })?;
            }
        }
        Ok(())
    }
}

impl Drop for Backdrop {
    fn drop(&mut self) {
        let _ = self.target.Close();
    }
}

// Only cut out internal gutters. The thin outer margin belongs to Tauri's
// resize handles. Window regions are relative to the outer frame, unlike CSS.
fn gutters(panels: &[Panel]) -> Vec<[i32; 4]> {
    let [header, first, ..] = panels else {
        return Vec::new();
    };
    let mut gaps = vec![[header[0], header[3], header[2], first[1]]];
    for pair in panels[1..].windows(2) {
        gaps.push([pair[0][2], first[1], pair[1][0], first[3]]);
    }
    gaps.retain(|[l, t, r, b]| l < r && t < b);
    gaps
}

fn cut_gaps(hwnd: HWND, panels: &[Panel]) -> WinResult<()> {
    let mut bounds = RECT::default();
    let mut origin = POINT::default();
    unsafe {
        GetWindowRect(hwnd, &mut bounds)?;
        ClientToScreen(hwnd, &mut origin).ok()?;
        let x = origin.x - bounds.left;
        let y = origin.y - bounds.top;
        let region = CreateRectRgn(0, 0, bounds.right - bounds.left, bounds.bottom - bounds.top);
        if region.is_invalid() {
            return Err(windows::core::Error::from_thread());
        }
        for [l, t, r, b] in gutters(panels) {
            let gap = CreateRectRgn(x + l, y + t, x + r, y + b);
            let result = CombineRgn(Some(region), Some(region), Some(gap), RGN_DIFF);
            let _ = DeleteObject(gap.into());
            if result == RGN_ERROR {
                let _ = DeleteObject(region.into());
                return Err(windows::core::Error::from_thread());
            }
        }
        // On success Windows takes ownership of the region.
        if SetWindowRgn(hwnd, Some(region), true) == 0 {
            let _ = DeleteObject(region.into());
            return Err(windows::core::Error::from_thread());
        }
    }
    Ok(())
}

#[derive(Default)]
struct Frame {
    backdrop: Option<Backdrop>,
    queue: Option<DispatcherQueueController>,
    cut: bool,
}

thread_local! {
    static FRAME: RefCell<Frame> = RefCell::default();
}

pub fn sync(window: tauri::WebviewWindow, layout: PanelLayout) -> Result<bool, String> {
    let hwnd = window.hwnd().map_err(|error| error.to_string())?;
    if !(3..=4).contains(&layout.panels.len())
        || layout
            .panels
            .iter()
            .chain(layout.maximize.iter())
            .flatten()
            .any(|x| !(0..=131072).contains(x))
    {
        return Err("Invalid panel bounds".into());
    }
    snap::position(&window, hwnd, layout.maximize);
    FRAME.with_borrow_mut(|frame| {
        if layout.through {
            if let Err(error) = cut_gaps(hwnd, &layout.panels) {
                unsafe { SetWindowRgn(hwnd, None, true) };
                frame.cut = false;
                return Err(error.to_string());
            }
        } else if frame.cut && unsafe { SetWindowRgn(hwnd, None, true) } == 0 {
            return Err(windows::core::Error::from_thread().to_string());
        }
        frame.cut = layout.through;
        let blur = layout.blur
            && UISettings::new()
                .and_then(|s| s.AdvancedEffectsEnabled())
                .unwrap_or(false);
        if blur && frame.backdrop.is_none() {
            frame.backdrop = Backdrop::new(hwnd, &mut frame.queue).ok();
        }
        if let Some(glass) = &frame.backdrop {
            if glass
                .update(if blur { &layout.panels } else { &[] })
                .is_err()
            {
                frame.backdrop = None;
            }
        }
        Ok(blur && frame.backdrop.is_some())
    })
}

pub fn shutdown() {
    snap::shutdown();
    FRAME.with_borrow_mut(|frame| {
        frame.backdrop = None;
        if let Some(queue) = frame.queue.take() {
            let _ = queue.ShutdownQueueAsync();
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_the_three_interior_gaps_pass_clicks_at_fractional_dpi() {
        let panels = [
            [14, 14, 1636, 91, 24],
            [14, 110, 294, 1011, 24],
            [313, 110, 1255, 1011, 24],
            [1274, 110, 1636, 1011, 24],
        ];
        assert_eq!(
            gutters(&panels),
            [
                [14, 91, 1636, 110],
                [294, 110, 313, 1011],
                [1255, 110, 1274, 1011],
            ]
        );
    }

    #[test]
    fn collapsed_navigation_and_hidden_preview_leave_no_old_gaps() {
        let panels = [
            [6, 6, 1530, 68, 19],
            [6, 76, 70, 906, 19],
            [78, 76, 1530, 906, 19],
        ];
        assert_eq!(gutters(&panels), [[6, 68, 1530, 76], [70, 76, 78, 906]]);
    }
}
