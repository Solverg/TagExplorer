// src/modal.ts
function e(e, { dismissOnBackdrop: t = !1 } = {}) {
	let n = !1;
	function r(t) {
		if (t.target !== e) return !1;
		let n = e.getBoundingClientRect();
		return t.clientX < n.left || t.clientX >= n.right || t.clientY < n.top || t.clientY >= n.bottom;
	}
	function i(e) {
		n = e.isPrimary && e.button === 0 && r(e);
	}
	function a(t) {
		let i = n && t.detail > 0 && r(t);
		n = !1, i && e.close();
	}
	return t && (e.addEventListener("pointerdown", i), e.addEventListener("click", a)), {
		open() {
			e.open || (n = !1, e.returnValue = "", e.showModal());
		},
		close(t) {
			e.open && e.close(t);
		},
		destroy() {
			t && (e.removeEventListener("pointerdown", i), e.removeEventListener("click", a));
		}
	};
}
export { e as createGlassModal };
