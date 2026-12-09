const logoUrl = new URL('../assets/pragati-education.png', import.meta.url).href

export function BrandMark({ className = 'w-9 h-9' }: { className?: string }) {
  return (
    <img
      src={logoUrl}
      alt="Pragati Education"
      className={`${className} rounded-lg object-contain`}
    />
  )
}
