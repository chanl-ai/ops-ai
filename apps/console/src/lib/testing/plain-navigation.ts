// The router's reading hooks answered from one plain record, for a test that draws a page outside a browser: the real
// ones read a router that only a running app has. A test sets `route` before it draws the page.

export const route: { params: Record<string, string>; search: string; pathname: string } = { params: {}, search: '', pathname: '/' };

export const useParams = () => route.params;
export const useSearchParams = () => new URLSearchParams(route.search);
export const usePathname = () => route.pathname;
const stay = () => undefined;
export const useRouter = () => ({ push: stay, replace: stay, back: stay, forward: stay, refresh: stay, prefetch: stay });
