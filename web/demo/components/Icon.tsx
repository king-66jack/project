import type { ReactNode, SVGProps } from 'react';

export type DemoIconName =
  | 'arrow-left'
  | 'arrow-right'
  | 'captions'
  | 'check'
  | 'close'
  | 'download'
  | 'film'
  | 'wave';

interface DemoIconProps extends SVGProps<SVGSVGElement> {
  name: DemoIconName;
  size?: number;
}

export function DemoIcon({ name, size = 18, ...props }: DemoIconProps) {
  const paths: Record<DemoIconName, ReactNode> = {
    'arrow-left': <><path d="m14.5 5.5-5 5 5 5" /><path d="M9.5 10.5H4" /></>,
    'arrow-right': <><path d="m9.5 5.5 5 5-5 5" /><path d="M14.5 10.5H20" /></>,
    captions: <><rect x="3" y="5" width="18" height="14" rx="2.5" /><path d="M7 10h4M7 14h3M14 10h3M14 14h3" /></>,
    check: <path d="m5 12.5 4.2 4.2L19 7" />,
    close: <><path d="m6 6 12 12M18 6 6 18" /></>,
    download: <><path d="M12 3v12m-4-4 4 4 4-4" /><path d="M4 16v3.5h16V16" /></>,
    film: <><rect x="3" y="4" width="18" height="16" rx="2.5" /><path d="M8 4v16M16 4v16M3 9h5M3 15h5M16 9h5M16 15h5" /></>,
    wave: <><path d="M3 10v4M7 7v10M11 4v16M15 8v8M19 6v12M23 10v4" /></>,
  };

  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.7"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
      {...props}
    >
      {paths[name]}
    </svg>
  );
}
