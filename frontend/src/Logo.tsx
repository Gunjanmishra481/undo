// The Undo mark: a counter-clockwise arrow around a rupee coin.
export default function Logo({ size = 40 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 120 120" role="img" aria-label="Undo logo">
      <path d="M 27.5 27.5 A 46 46 0 1 1 15.6 71.9" fill="none" stroke="#6E9BFF" strokeWidth="10" strokeLinecap="round" />
      <path d="M 20.4 34.6 L 38.1 32.5 L 22.5 16.9 Z" fill="#6E9BFF" stroke="#6E9BFF" strokeWidth="3" strokeLinejoin="round" />
      <circle cx="60" cy="60" r="26" fill="#3DDC97" />
      <path
        d="M 49 47 H 71 M 49 56 H 71 M 53 47 C 66 47 66 65 51 65 L 66 76"
        fill="none"
        stroke="#0B1530"
        strokeWidth="5"
        strokeLinecap="round"
        strokeLinejoin="round"
      />
    </svg>
  )
}
