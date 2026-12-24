import type { CatalogModel, ProviderConnection, ProviderConnectionInput, ProviderTypeInfo, SharedDefault } from '@/lib/types/models';
import type { ListParams, ListResult } from '@/lib/types/query';

/**
 * The account's model provider connections on models-service (`/v1/models/providers`): account admins
 * (settings.manage, held in the Security team) list and add them; a connection names its key, never holds it.
 */
export interface ProviderConnectionsApi {
  /** 403 `admin_only` for anyone else. */
  list(p: ListParams): Promise<ListResult<ProviderConnection>>;
  /** 400 naming the field the type refuses; 409 `provider_exists` for a name in use. With scope `install`, a
   * connection of the install's shared scope, for a holder of install.manage (403 otherwise). */
  create(input: ProviderConnectionInput, scope?: 'install'): Promise<{ id: string; name: string; type: string }>;
  /** Deletes the connection, the retired alias versions on it, and its saved key when no other connection signs in with
   * it. 409 `connection_in_use` naming the aliases while any is served from it; 404 when the account has none. */
  remove(id: string): Promise<void>;
  /** The install's shared default model as this account sees it; 404 `shared_default_off` while public sign-up is
   * on, `shared_default_missing` when none is stored. */
  shared(): Promise<SharedDefault>;
  /** The provider types a connection can be made of, each with its fields as a JSON Schema (`x-secret` fields are saved sealed). */
  types(): Promise<ProviderTypeInfo[]>;
  /** The catalog's models for a connection (capabilities, context, price); empty for a type the catalog does not hold. */
  catalog(providerId: string): Promise<CatalogModel[]>;
}
