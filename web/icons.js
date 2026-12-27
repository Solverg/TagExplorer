// Stroke icons share the same 24 px view box. Only constant paths enter the SVG.
const paths = {
  redo: "M14 4l6 6-6 6M20 10H9a6 6 0 0 0-6 6v3",
  sequence: "M3 5h14v14H3ZM21 6v12M8 9l5 3-5 3Z",
  pin: "M15 3l6 6-4 1-4 5v4l-8-8h4l5-4ZM9 15l-6 6",
  left: "M15 5l-7 7 7 7", right: "M9 5l7 7-7 7", down: "M5 9l7 7 7-7",
  up: "M5 11l7-7 7 7M12 5v15", undo: "M9 5L4 10l5 5M4 10h10a6 6 0 016 6v3",
  refresh: "M20 11a8 8 0 10-2 6M20 5v6h-6",
  search: "M17 10a7 7 0 11-14 0 7 7 0 1114 0M15 15l6 6",
  settings: "M3 6h5m4 0h9M3 12h10m4 0h4M3 18h3m4 0h11M8 6a2 2 0 104 0 2 2 0 10-4 0M13 12a2 2 0 104 0 2 2 0 10-4 0M6 18a2 2 0 104 0 2 2 0 10-4 0",
  sun: "M17 12a5 5 0 11-10 0 5 5 0 0110 0M12 1v2m0 18v2M1 12h2m18 0h2M4 4l2 2m12 12l2 2M4 20l2-2M18 6l2-2",
  moon: "M21 13A9 9 0 1111 3a7 7 0 0010 10Z",
  panel: "M4 4h16q2 0 2 2v12q0 2-2 2H4q-2 0-2-2V6q0-2 2-2ZM15 4v16",
  minimize: "M5 12h14", maximize: "M5 5h14v14H5Z", restore: "M5 8h11v11H5ZM8 8V5h11v11h-3",
  folder: "M2 18V6q0-2 2-2h5l3 3h8q2 0 2 2v9q0 2-2 2H4q-2 0-2-2Z",
  open: "M2 18V6q0-2 2-2h5l3 3h8v3M2 19l3-9h18l-3 10H3Z",
  document: "M5 3h10l4 4v14H5ZM9 12h6m-6 4h5M13 3v5h5",
  file: "M5 3h10l4 4v14H5ZM13 3v5h5",
  sorter: "M4 5h13m-4-3 4 3-4 3M20 19H7m4-3-4 3 4 3M3 12h18",
  branch: "M5 4v10q0 3 3 3h6M5 7h9M14 5h6v5h-6ZM14 15h6v5h-6Z",
  filter: "M3 5h18l-7 8v6l-4 2v-8Z",
  list: "M8 5h13M8 12h13M8 19h13M3 5h.4M3 12h.4M3 19h.4",
  grid: "M4 4h6v6H4ZM14 4h6v6h-6ZM4 14h6v6H4ZM14 14h6v6h-6Z",
  tag: "M3 4h9l9 9-8 8-10-10ZM9 8a1 1 0 11-2 0 1 1 0 112 0",
  eye: "M2 12Q12-3 22 12 12 27 2 12ZM15 12a3 3 0 11-6 0 3 3 0 116 0",
  close: "M6 6l12 12M6 18L18 6", more: "M5 12h.1M12 12h.1M19 12h.1",
  block: "M21 12a9 9 0 11-18 0 9 9 0 1118 0M6 18L18 6",
  image: "M3 4h18v16H3ZM4 17l5-5 4 4 3-3 5 5M17 9a1.5 1.5 0 11-3 0 1.5 1.5 0 113 0",
  video: "M3 5h18v14H3ZM10 9l5 3-5 3Z",
  audio: "M9 18V6l11-3v13M9 18a3 2.5 0 11-6 0 3 2.5 0 116 0M20 16a3 2.5 0 11-6 0 3 2.5 0 116 0",
  Desktop: "M2 4h20v13H2ZM12 17v4M8 21h8",
  Download: "M12 3v12l-5-5m5 5 5-5M4 16v4h16v-4",
  home: "M2 11L12 3l10 8M5 9v11h5v-6h4v6h5V9",
  drive: "M2 14l3-9h14l3 9v5H2ZM2 14h20M6 17h.1M10 17h.1",
  warning: "M12 2l10 18H2ZM12 9v4m0 3v.2",
  check: "M4 12l5 5 11-11", plus: "M4 12h16M12 4v16",
  trash: "M4 6h16M6 6l1 15h10l1-15M9 6V3h6v3M10 10v7m4-7v7",
  edit: "M4 16L17 3l4 4L8 20H4ZM14 6l4 4",
};
Object.assign(paths, { Pictures: paths.image, Movies: paths.video, Music: paths.audio, Documents: paths.document });

export function icon(key) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  for (const [name, value] of Object.entries({viewBox:"0 0 24 24", fill:"none", stroke:"currentColor",
    "stroke-width":key === "more" ? 3.5 : 1.75, "stroke-linecap":"round", "stroke-linejoin":"round", "aria-hidden":true}))
    svg.setAttribute(name, value);
  const path = document.createElementNS(svg.namespaceURI, "path");
  path.setAttribute("d", paths[key] || paths.file);
  svg.append(path);
  return svg;
}
