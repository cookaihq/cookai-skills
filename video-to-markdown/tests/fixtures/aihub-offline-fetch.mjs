// Test-only transport for the installed public CLI. Never imported by Video.
import { appendFileSync } from 'node:fs';

function v3TranscriptData() {
  return {
    transcripts: [{
      text: 'First sentence.Second sentence.',
      channel_id: 0,
      sentences: [
        { text: 'First sentence.', begin_time: 200, end_time: 500, speaker_id: 0 },
        { text: 'Second sentence.', begin_time: 600, end_time: 1000, speaker_id: 0 },
      ],
    }],
  };
}

globalThis.fetch = async (input, options = {}) => {
  const url = new URL(input instanceof Request ? input.url : input);
  const method = options.method ?? (input instanceof Request ? input.method : 'GET');
  const headers = new Headers(options.headers ?? (input instanceof Request ? input.headers : undefined));
  const contentType = (headers.get('content-type') ?? '').toLowerCase();
  const isStringBody = typeof options.body === 'string';
  const body = isStringBody && options.body.length > 0 ? JSON.parse(options.body) : {};
  const logEntry = (entry) => {
    appendFileSync(process.env.VTM_FIXTURE_LOG, JSON.stringify(entry) + '\n');
  };
  if (url.origin !== 'https://api.aihubmax.com') {
    logEntry({ method, path: url.pathname, model: body.model });
    throw new Error('Offline fixture denied unexpected origin');
  }
  let result;
  let status = 200;
  if (url.pathname === '/v1/models') {
    logEntry({ method, path: url.pathname, model: body.model });
    result = { data: [{ id: 'paraformer-v2' }] };
  } else if (url.pathname === '/api/pricing') {
    logEntry({ method, path: url.pathname, model: body.model });
    result = {
      data: [{ model_name: 'paraformer-v2', quota_type: 1, model_price: 1, enable_groups: ['default'] }],
      group_ratio: { default: 1 },
    };
  } else if (url.pathname === '/e/v1/configs/llm_generations_models') {
    logEntry({ method, path: url.pathname, model: body.model });
    result = { data: [{ id: 'gemini-4-hydrogen', capabilities: ['audio'] }] };
  } else if (method === 'POST' && url.pathname === '/v3/task/submit') {
    const isMultipart = contentType.startsWith('multipart/form-data') || (options.body && !isStringBody);
    if (isMultipart) {
      const chunks = [];
      if (options.body && typeof options.body[Symbol.asyncIterator] === 'function') {
        for await (const chunk of options.body) chunks.push(Buffer.from(chunk));
      }
      const raw = Buffer.concat(chunks);
      const text = raw.toString('latin1');
      const modelMatch = /name="model"\r\n\r\n([^\r\n]+)/.exec(text);
      const nameMatch = /name="file_name"\r\n\r\n([^\r\n]+)/.exec(text);
      const fileStart = text.indexOf('Content-Type: application/octet-stream\r\n\r\n');
      let size = 0;
      if (fileStart >= 0) {
        const dataStart = fileStart + 'Content-Type: application/octet-stream\r\n\r\n'.length;
        const boundaryEnd = text.lastIndexOf('\r\n--');
        size = boundaryEnd > dataStart ? boundaryEnd - dataStart : 0;
      }
      logEntry({ method, path: url.pathname, model: modelMatch ? modelMatch[1] : 'aihub-file-upload', kind: 'upload' });
      if (process.env.VTM_FIXTURE_SCENARIO === 'upload-unknown') {
        result = { error: { code: 'uncertain' } }; status = 503;
      } else {
        result = { id: 'synthetic-file-v3', size, filename: nameMatch ? nameMatch[1] : 'audio.mp3',
          url: 'https://api.aihubmax.com/fixture-audio', created: 0, expires_at: 86400 };
      }
    } else {
      logEntry({ method, path: url.pathname, model: body.model, kind: 'submit' });
      result = {
        task_id: 'synthetic-task',
        id: 'synthetic-task',
        model: body.model ?? 'paraformer-v2',
        status: 'SUBMITTED',
      };
    }
  } else if (method === 'POST' && url.pathname === '/v3/task/fetch') {
    logEntry({ method, path: url.pathname, model: body.model });
    if (process.env.VTM_FIXTURE_INTERRUPT_QUERY === '1') process.exit(86);
    if (process.env.VTM_FIXTURE_QUERY_FAILED === '1') {
      result = { error: { code: 'denied', message: 'Synthetic V3 batch query denied' } }; status = 403;
    } else {
      const ids = Array.isArray(body.ids) ? body.ids : [];
      result = {
        tasks: ids.map((taskId) => ({
          task_id: taskId,
          id: taskId,
          model: 'paraformer-v2',
          status: 'SUCCESS',
          data: v3TranscriptData(),
        })),
      };
    }
  } else if (method === 'GET' && url.pathname === '/v3/task/synthetic-task') {
    logEntry({ method, path: url.pathname, model: body.model });
    if (process.env.VTM_FIXTURE_INTERRUPT_QUERY === '1') process.exit(86);
    if (process.env.VTM_FIXTURE_QUERY_FAILED === '1') {
      result = { error: { code: 'denied', message: 'Synthetic V3 query denied' } }; status = 403;
    } else {
      result = {
        task_id: 'synthetic-task',
        id: 'synthetic-task',
        model: 'paraformer-v2',
        status: 'SUCCESS',
        data: v3TranscriptData(),
      };
    }
  } else if (url.pathname === '/e/v1/files/upload/base64') {
    logEntry({ method, path: url.pathname, model: body.model });
    if (!process.env.VTM_FIXTURE_REVIEW_MODE && body.auto_cleanup !== false) throw new Error('Fixture expected retained ASR upload');
    if (process.env.VTM_FIXTURE_SCENARIO === 'upload-unknown') {
      result = { error: { code: 'uncertain' } }; status = 503;
    } else result = { id: 'synthetic-file', size: Buffer.from(body.file_data, 'base64').length,
      filename: body.file_name, url: 'https://api.aihubmax.com/fixture-audio', created: 0 };
  } else if (method === 'POST' && url.pathname === '/e/v1/llm/generations') {
    logEntry({ method, path: url.pathname, model: body.model });
    if (process.env.VTM_FIXTURE_REVIEW_MODE === 'rejected') {
      result = { error: { code: 'insufficient_user_quota' } }; status = 403;
    } else {
      if (!body.messages?.some(message => message.role === 'system')) throw new Error('Review requires system instructions');
      const input = JSON.parse(body.messages.find(message => message.role === 'user').content[0].text);
      const assets = [...input.artifacts.map(asset => asset.id), ...input.inputs_in_content_order.map(asset => asset.id)];
      const report = {
        findings: input.requirements.map(requirement => ({ requirement_id: requirement.id, verdict: 'mismatched',
          evidence: assets.map(asset_id => ({ asset_id, observation: 'Synthetic speech differs from the sine-tone source.', location: '0–2 seconds' })) })),
        coverage: assets.map(asset_id => ({ asset_id, complete: true, note: 'Synthetic full-coverage fixture',
          ...(asset_id.startsWith('source') ? { time_ranges: [[0, 2]], audio_checked: true } : {}) })),
      };
      result = { id: 'synthetic-review', model: body.model,
        status: process.env.VTM_FIXTURE_REVIEW_MODE === 'pending' ? 'pending' : 'completed', results: [{ text: JSON.stringify(report) }] };
    }
  } else if (method === 'POST' && url.pathname.endsWith('/generations')) {
    logEntry({ method, path: url.pathname, model: body.model });
    result = { id: 'synthetic-task', model: body.model, status: 'pending' };
  } else if (url.pathname === '/e/v1/tasks/synthetic-task') {
    logEntry({ method, path: url.pathname, model: body.model });
    if (process.env.VTM_FIXTURE_INTERRUPT_QUERY === '1') process.exit(86);
    if (process.env.VTM_FIXTURE_QUERY_FAILED === '1') {
      result = { error: { code: 'denied' } }; status = 403;
    } else result = { id: 'synthetic-task', model: 'paraformer-v2', status: 'completed', results: [v3TranscriptData()] };
  } else {
    logEntry({ method, path: url.pathname, model: body.model });
    throw new Error('Offline fixture denied unhandled request ' + method + ' ' + url.pathname);
  }
  const text = JSON.stringify(result);
  return new Response(text, { status, headers: { 'content-type': 'application/json', 'content-length': String(Buffer.byteLength(text)) } });
};
