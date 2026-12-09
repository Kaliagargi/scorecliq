import React from 'react'

export const BrandMark: React.FC<{ className?: string }> = ({ className = 'w-9 h-9' }) => (
  <svg
    viewBox="0 0 40 40"
    fill="none"
    xmlns="http://www.w3.org/2000/svg"
    className={className}
    aria-label="Pragati Education ScoreClick Emblem"
  >
    <rect x="1.5" y="1.5" width="37" height="37" rx="9" fill="#202023" stroke="#E3CAA0" strokeWidth="1.5" />
    <path
      d="M11 28V12H16.5C19.3 12 21 13.5 21 16.1C21 18.7 19.3 20.3 16.5 20.3H13.8V28H11ZM13.8 17.9H16.2C17.5 17.9 18.2 17.2 18.2 16.1C18.2 15 17.5 14.3 16.2 14.3H13.8V17.9Z"
      fill="#E3CAA0"
    />
    <path
      d="M22.5 28V12H30.5V14.4H25.3V18.7H29.8V21.1H25.3V25.6H30.7V28H22.5Z"
      fill="#F6F3ED"
    />
  </svg>
)
