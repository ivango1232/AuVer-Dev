import { createContext, useCallback, useEffect, useLayoutEffect, useState } from 'react'
import type { MouseEvent } from 'react'

export const NavigationContext = createContext<(href: string) => void>(href => location.assign(href))

function currentRoute() {
  return { pathname: location.pathname, search: location.search, direction: 'initial' }
}

function depth(path: string) {
  // Comparison and version detail both open from history.
  return path.split('/').filter(Boolean).length + Number(path.endsWith('/compare'))
}

export function useNavigation() {
  const [route, setRoute] = useState(currentRoute)

  const syncLocation = useCallback(() => {
    const next = currentRoute()
    setRoute(previous => {
      if (previous.pathname === next.pathname && previous.search === next.search) return previous
      const direction = previous.pathname === next.pathname ? 'paging'
        : depth(next.pathname) < depth(previous.pathname) ? 'back' : 'forward'
      return { ...next, direction }
    })
  }, [])

  useEffect(() => {
    window.addEventListener('popstate', syncLocation)
    return () => window.removeEventListener('popstate', syncLocation)
  }, [syncLocation])

  useLayoutEffect(() => {
    if (route.direction === 'initial') return
    window.scrollTo(0, 0)
    document.getElementById('main')?.focus({ preventScroll: true })
  }, [route])

  const navigate = useCallback((href: string) => {
    // An import or restore can finish after the user has left its view.
    if (route.pathname !== location.pathname) return
    const url = new URL(href, location.href)
    if (url.href === location.href) return
    window.history.pushState(null, '', url)
    syncLocation()
  }, [route.pathname, syncLocation])

  function followLink(event: MouseEvent) {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey ||
        event.shiftKey || event.altKey || !(event.target instanceof Element)) return
    const link = event.target.closest<HTMLAnchorElement>('a[href]')
    if (!link || link.hasAttribute('download') || (link.target && link.target !== '_self') ||
        link.origin !== location.origin || link.hash || link.relList.contains('external')) return
    if (link.pathname !== '/' && !/^\/datasets(?:\/|$)/.test(link.pathname)) return
    event.preventDefault()
    navigate(link.href)
  }

  return { route, navigate, followLink }
}
