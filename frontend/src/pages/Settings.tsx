import { GitLabTokenPanel } from "../components/GitLabTokenPanel";

export function Settings() {
  return (
    <div className="space-y-6">
      <h1 className="text-2xl font-semibold">Settings</h1>
      <GitLabTokenPanel />
    </div>
  );
}
