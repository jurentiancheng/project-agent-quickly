/** 内联 SVG 图标：零依赖，颜色/尺寸跟随 font-size 与 currentColor */
const box = {
  width: 16,
  height: 16,
  viewBox: '0 0 24 24',
  fill: 'none',
  stroke: 'currentColor',
  strokeWidth: 1.8,
  strokeLinecap: 'round' as const,
  strokeLinejoin: 'round' as const,
  'aria-hidden': true,
};

export function ChatIcon() {
  return (
    <svg {...box}>
      <path d="M21 11.5a7.5 7.5 0 0 1-7.5 7.5H8l-4 3v-4.2A7.5 7.5 0 0 1 13.5 4 7.5 7.5 0 0 1 21 11.5Z" />
    </svg>
  );
}

export function SkillIcon() {
  return (
    <svg {...box}>
      <path d="M9 4h6v3a2 2 0 1 0 4 0h1v6h-3a2 2 0 1 0 0 4h3v3h-7v-3a2 2 0 1 0-4 0v3H4v-6h3a2 2 0 1 0 0-4H4V4h5Z" />
    </svg>
  );
}

export function PlugIcon() {
  return (
    <svg {...box}>
      <path d="M9 3v6M15 3v6M6 9h12v3a6 6 0 0 1-6 6 6 6 0 0 1-6-6V9ZM12 18v3" />
    </svg>
  );
}

export function RefreshIcon() {
  return (
    <svg {...box}>
      <path d="M20 11a8 8 0 1 0-2.3 5.6M20 5v6h-6" />
    </svg>
  );
}

export function PlusIcon() {
  return (
    <svg {...box}>
      <path d="M12 5v14M5 12h14" />
    </svg>
  );
}

export function TrashIcon() {
  return (
    <svg {...box}>
      <path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6" />
    </svg>
  );
}

export function SendIcon() {
  return (
    <svg {...box}>
      <path d="M4 12 20 4l-6 16-3.5-6L4 12Z" />
    </svg>
  );
}

export function StopIcon() {
  return (
    <svg {...box}>
      <rect x="6" y="6" width="12" height="12" rx="2" />
    </svg>
  );
}

export function LinkIcon() {
  return (
    <svg {...box}>
      <path d="M10 13a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7L11.5 6M14 11a4 4 0 0 0-5.7 0l-3 3A4 4 0 0 0 11 19.7L12.5 18" />
    </svg>
  );
}

export function LogoMark() {
  return (
    <svg width="22" height="22" viewBox="0 0 24 24" fill="none" aria-hidden="true">
      <defs>
        <linearGradient id="pi-mark" x1="0" y1="0" x2="24" y2="24">
          <stop offset="0" stopColor="#7fa8ff" />
          <stop offset="1" stopColor="#b98cff" />
        </linearGradient>
      </defs>
      <rect x="1.5" y="1.5" width="21" height="21" rx="6" stroke="url(#pi-mark)" strokeWidth="1.6" />
      <path d="M8.6 17V8.4h3.1a2.9 2.9 0 0 1 0 5.8H8.6M15.2 17V8.4" stroke="url(#pi-mark)" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
    </svg>
  );
}
