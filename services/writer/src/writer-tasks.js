import { createHash } from 'node:crypto';

/** Ephemeral command executor; SQLite in the Python worker owns durable progress.
 * A process loss intentionally forgets these handles and requires reconciliation.
 */
export class WriterTasks {
  constructor(controller) {
    this.controller = controller;
    this.tasks = new Map();
    this.active = null;
  }

  snapshot(task) {
    return {
      task_id: task.id, status: task.status, verified: task.verified,
      completed_sequences: [...task.completed], mutation_started: task.mutationStarted,
      progress: { ...task.progress, elapsed_ms: (task.finished ?? Date.now()) - task.started },
      ...(task.errorCode ? { error_code: task.errorCode } : {}),
      ...(task.structured ? { text_verified: true, requires_structured_verification: true } : {}),
    };
  }

  get(id) {
    const task = this.tasks.get(id);
    if (!task) throw Object.assign(new Error('task not found; reconcile the document before retrying'), { httpStatus: 404 });
    return task;
  }

  start(body, browserBusy = false) {
    if (typeof body.taskId !== 'string' || !/^[A-Za-z0-9_-]{1,100}$/u.test(body.taskId)) throw new Error('invalid taskId');
    const fingerprint = createHash('sha256').update(JSON.stringify(body)).digest('hex');
    const known = this.tasks.get(body.taskId);
    if (known) {
      if (known.fingerprint !== fingerprint) throw Object.assign(new Error('taskId already used with another payload'), { httpStatus: 409 });
      return this.snapshot(known);
    }
    if (browserBusy || this.active) throw Object.assign(new Error('browser is busy'), { httpStatus: 409, error_code: 'BROWSER_BUSY' });
    // Keep completed command metadata bounded. An evicted task must be reconciled,
    // never blindly recreated by the durable worker using an old handle.
    if (this.tasks.size >= 100) {
      for (const [id, item] of this.tasks) {
        if (item.status !== 'running') { this.tasks.delete(id); break; }
      }
    }
    const task = { id: body.taskId, fingerprint, status: 'running', verified: false,
      completed: [], mutationStarted: false, progress: {}, started: Date.now(), cancelled: false };
    this.tasks.set(task.id, task);
    this.active = task;
    Promise.resolve().then(async () => {
      try {
        const result = await this.controller.replaceAnchoredAnswers(body, {
          cancelled: () => task.cancelled,
          onProgress: progress => {
            if (progress?.stage === 'typing') task.mutationStarted = true;
            // Deliberate allowlist: do not retain answers or exported text here.
            for (const key of ['sequence', 'characters_sent', 'characters_total', 'stage', 'typing_ms', 'verification_ms', 'selection_ms']) {
              const value = progress?.[key];
              if (typeof value === 'number' && Number.isFinite(value)) task.progress[key] = value;
              else if (key === 'stage' && ['selection', 'typing', 'verification'].includes(value)) task.progress.stage = value;
            }
          },
        });
        const hasTabs = body.entries[0].answer.includes('\t');
        const structured = hasTabs && result?.verified === false && result?.text_verified === true && result?.requires_structured_verification === true;
        if (hasTabs && !structured) throw new Error('literal tab requires structured verification');
        if (result?.status !== 'completed' || (result.verified !== true && !structured) || JSON.stringify(result.completed_sequences) !== '[1]') throw new Error('task verification incomplete');
        task.status = 'completed'; task.structured = structured; task.verified = !structured; task.completed = [1]; task.mutationStarted = true;
      } catch (error) {
        task.status = task.cancelled ? 'cancelled' : 'failed';
        task.errorCode = /^[A-Z][A-Z0-9_]{0,63}$/u.test(error.error_code || '') ? error.error_code : task.cancelled ? 'CANCELLED' : 'WRITER_FAILED';
        task.mutationStarted = typeof error.mutation_started === 'boolean' ? error.mutation_started : null;
      } finally {
        task.finished = Date.now();
        if (this.active === task) this.active = null;
      }
    });
    return this.snapshot(task);
  }

  cancel(id) {
    const task = this.get(id);
    if (task.status === 'running') task.cancelled = true;
    return this.snapshot(task);
  }
}
