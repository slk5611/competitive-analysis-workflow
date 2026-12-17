// Send the finished report to the backend.
const ctx = requestContext();
const { report, llm } = $input.first().json;
const result = await sendCallback(ctx, 'completed', { report, llm, progress: 'Report ready' });
return [{ json: { callback: result, analysis_id: ctx.analysis_id } }];
