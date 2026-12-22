import { useEffect, useState } from 'react'

// Live CSS media-query match: re-renders when the viewport crosses the query.
export default function useMediaQuery(query) {
  const [matches, setMatches] = useState(() => window.matchMedia(query).matches)

  useEffect(() => {
    const mq = window.matchMedia(query)
    const onChange = () => setMatches(mq.matches)
    onChange()
    // `change` covers resizes and rotation; `resize` is the fallback for
    // browsers (old Safari) and device emulation that never fire it
    mq.addEventListener?.('change', onChange)
    window.addEventListener('resize', onChange)
    return () => {
      mq.removeEventListener?.('change', onChange)
      window.removeEventListener('resize', onChange)
    }
  }, [query])

  return matches
}
