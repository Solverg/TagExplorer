// src/appearance.ts
function e(e, { theme: t, quality: n }) {
	t !== void 0 && (e.dataset.gkTheme = t), n !== void 0 && (e.dataset.gkQuality = n);
}
export { e as setAppearance };
