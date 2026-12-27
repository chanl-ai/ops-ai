import { knowledgeApiUrl } from '@/lib/api';

/**
 * The knowledge service's public address, as a push source's sample request names it. In a file of its own: the embed
 * app type-checks the knowledge hooks against its own, smaller API module, which has no such address.
 */
export const useKnowledgeApiUrl = () => knowledgeApiUrl;
