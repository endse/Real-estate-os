/** The product's mark: a house whose windows are three sound bars, on a plum square. */
export function Mark({ className }: { className?: string }) {
  return (
    <svg viewBox="0 0 34 34" aria-hidden="true" className={className}>
      <rect width="34" height="34" rx="10" fill="#3b1233" />
      <path d="M8 17.5 17 9l9 8.5V25a1.5 1.5 0 0 1-1.5 1.5h-15A1.5 1.5 0 0 1 8 25z" fill="#ff9d8a" />
      <path d="M13.5 19.5v2M17 17.5v6M20.5 19.5v2" stroke="#3b1233" strokeWidth="2" strokeLinecap="round" />
    </svg>
  );
}
