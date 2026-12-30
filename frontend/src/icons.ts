// 图标只接受这里的静态路径，消息和交付物始终作为纯文本渲染。
function icon(path: string) {
  return '<svg aria-hidden="true" viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><path d="' + path + '"/></svg>'
}

export const icons = {
  today: icon('M5 4h10q2 0 2 2v9q0 2-2 2H5q-2 0-2-2V6q0-2 2-2ZM6 2v4m8-4v4M3 8h14M7 12h3'),
  inbox: icon('M2 11l3-7h10l3 7v4q0 2-2 2H4q-2 0-2-2ZM2 11h5l1.5 2h3l1.5-2h5'),
  todo: icon('M2.5 5l1.4 1.4L6.5 3.5M9 5h8M2.5 10l1.4 1.4 2.6-2.9M9 10h8M3 15h2m4 0h8'),
  task: icon('M7 6V4q0-1 1-1h4q1 0 1 1v2M4 6h12q2 0 2 2v7q0 2-2 2H4q-2 0-2-2V8q0-2 2-2ZM2 10q8 3 16 0M10 11v2'),
  review: icon('M7 4H5q-1.5 0-1.5 2v10Q3.5 18 5 18h10q1.5 0 1.5-2V6Q16.5 4 15 4h-2M7 2.5h6V6H7ZM7 11.5l2 2 4-4'),
  project: icon('M2 6q0-2 2-2h3l2 2h7q2 0 2 2v7q0 2-2 2H4q-2 0-2-2Z'),
  settings: icon('M2.5 5h4m4 0h7M2.5 10h9m4 0h2M2.5 15h2m4 0h9M6.5 5a2 2 0 1 0 4 0 2 2 0 1 0-4 0M11.5 10a2 2 0 1 0 4 0 2 2 0 1 0-4 0M4.5 15a2 2 0 1 0 4 0 2 2 0 1 0-4 0'),
  search: icon('M14.5 8.5a6 6 0 1 1-12 0 6 6 0 1 1 12 0ZM13 13l4.5 4.5'),
  create: icon('M10 3v14M3 10h14'),
  paste: icon('M5 16H4q-1 0-1-1V5q0-1 1-1h2m6 0h2q1 0 1 1v1M6 2h6v4H6Zm2 7h9v9H8Z'),
  link: icon('M8.5 6l2.5-2.5a4 4 0 0 1 5.5 5.6L14 11.5m-2.5 2.5L9 16.5A4 4 0 0 1 3.5 11L6 8.5m1 4.5 6-6'),
  wait: icon('M17.5 10a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0ZM10 5.5V10l3 2'),
  external: icon('M5 15 15 5M5 5h10v10'),
  expand: icon('M5 8l5 5 5-5'),
  previous: icon('M12 5l-5 5 5 5'),
  next: icon('M8 5l5 5-5 5'),
  more: icon('M4 10h.1m5.9 0h.1m5.9 0h.1'),
  copy: icon('M6.5 7H16q1 0 1 1v9H7q-1 0-1-1V8q0-1 .5-1ZM3 13V3h10'),
  close: icon('M5 5l10 10M15 5 5 15'),
  check: icon('M4 10.5l4 4 8-9'),
}
