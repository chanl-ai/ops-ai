import { WhatsNew } from '@/components/shared/whats-new';

import { HeaderNotifications } from './header-notifications';
import { HeaderSearch } from './header-search';

/**
 * Search, What's new and notifications in the site header. Drawn once per page: a second copy would bind ⌘K twice and
 * toast every notification twice. A chat page with no site header has them in its menu (header-menu.tsx).
 */
export function HeaderActions() {
  return (
    <>
      <HeaderSearch />
      <WhatsNew />
      <HeaderNotifications />
    </>
  );
}
