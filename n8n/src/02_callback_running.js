// Tell the backend the workflow has started.
const ctx = requestContext();
const result = await sendCallback(ctx, 'running', { progress: 'Researching public websites' }, { bestEffort: true });
return [{ json: { callback: result } }];
