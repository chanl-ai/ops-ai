// The sdk layer: each step is one command of sdk_py.py, made with the Python SDK's typed calls.
import { type Layer, type Run, type Target, python } from './target.ts';

export class Sdk implements Layer {
  constructor(private t: Target) {}
  async publishCopy() { return python('publish_copy', this.t); }
  async sendNotice(workflowId: string) { return python('send_notice', { ...this.t, workflowId }); }
  async correctAndApprove(run: Run, field: string, value: string) {
    return python('correct_and_approve', { ...this.t, ...run, field, value });
  }
  async facts(run: Run, settle = false) { return python('facts', { ...this.t, ...run, settle }); }
  async teardown(ids: { runIds: string[]; workflowIds?: string[]; fileIds?: string[]; typeId?: string }) {
    return python('teardown', { ...this.t, ...ids });
  }
}
