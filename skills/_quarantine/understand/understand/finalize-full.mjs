import { realpathSync } from 'node:fs';
import { join } from 'node:path';
import { buildFingerprintStore } from '../../packages/core/dist/fingerprint.js';
import { builtinLanguageConfigs } from '../../packages/core/dist/languages/configs/index.js';
import { PluginRegistry } from '../../packages/core/dist/plugins/registry.js';
import { commitAnalysisPublication, recoverAnalysisPublication, stageAnalysisPublication } from '../../packages/core/dist/persistence/publication.js';
import { resolveUaDir } from '../../packages/core/dist/persistence/data-directory.js';
import { validateGraph } from '../../packages/core/dist/schema.js';
import { readJson, validateFullAnalysis, verifySourceSnapshot } from './full-analysis-contract.mjs';
import { assertAnalysisInputs, readAnalysisRun } from './analysis-resume.mjs';

const [argument] = process.argv.slice(2);
if (!argument || process.argv.length !== 3) throw new Error('Usage: node finalize-full.mjs <projectRoot>');
const root = realpathSync(argument);
const uaDir = resolveUaDir(root);
recoverAnalysisPublication(uaDir);
const intermediate = join(uaDir, 'intermediate');
assertAnalysisInputs(root, readAnalysisRun(root).run);
const candidate = readJson(join(intermediate, 'assembled-graph.json'));
const { scan, analysis } = validateFullAnalysis(root, candidate);
const files = analysis.completedFiles;
if (files.length === 0) throw new Error('No files completed analysis; previous graph remains published');
candidate.analysis = analysis;
if (analysis.failures.some(failure => failure.stage === 'architecture')) candidate.layers = [];
if (analysis.failures.some(failure => failure.stage === 'tour')) candidate.tour = [];
const validation = validateGraph(candidate);
if (!validation.success || validation.issues.length > 0) {
  throw new Error(`Graph validation failed: ${validation.fatal ?? validation.issues.map(issue => issue.message).join('; ')}`);
}
const graph = validation.data;
const commit = graph.project.gitCommitHash;
verifySourceSnapshot(root, scan, commit);

const configs = builtinLanguageConfigs.filter(config => config.treeSitter);
const { TreeSitterPlugin } = await import('../../packages/core/dist/plugins/tree-sitter-plugin.js');
const { registerAllParsers } = await import('../../packages/core/dist/plugins/parsers/index.js');
const parser = new TreeSitterPlugin(configs);
await parser.init();
const registry = new PluginRegistry();
registry.register(parser);
await registerAllParsers(registry);
const fingerprints = buildFingerprintStore(root, files, registry, commit, {
  structuralFingerprintLanguages: new Set(configs.map(config => config.id)),
});
if (Object.keys(fingerprints.files).length !== files.length) throw new Error('Fingerprint inventory is incomplete');
verifySourceSnapshot(root, scan, commit);
const analyzedAt = new Date().toISOString();
graph.project.analyzedAt = analyzedAt;
stageAnalysisPublication(uaDir, {
  'knowledge-graph.json': graph,
  'fingerprints.json': fingerprints,
  'meta.json': { lastAnalyzedAt: analyzedAt, gitCommitHash: commit, version: '1.0.0', analyzedFiles: files.length },
});
commitAnalysisPublication(uaDir);
process.stdout.write(`Analysis finalized (${analysis.status}): ${files.length}/${analysis.expectedFiles.length} files\n`);
