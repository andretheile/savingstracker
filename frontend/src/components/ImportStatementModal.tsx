import React, { useState } from 'react';
import { AlertCircle, CheckCircle2, Loader2, Upload } from 'lucide-react';
import { getApiBase } from '../api';

interface ImportAccount {
  id: string;
  name: string;
  iban: string | null;
}

interface ImportResult {
  account_name: string;
  account_created: boolean;
  source: string;
  rows: number;
  new_transactions: number;
  duplicates: number;
  skipped: number;
  first_date: string | null;
  last_date: string | null;
  balance_updated: boolean;
  warnings: string[];
}

interface ImportStatementModalProps {
  accounts: ImportAccount[];
  onClose: () => void;
  onImported: () => void | Promise<void>;
}

const NEW_ACCOUNT = '__new__';

export const ImportStatementModal: React.FC<ImportStatementModalProps> = ({ accounts, onClose, onImported }) => {
  const [file, setFile] = useState<File | null>(null);
  const [target, setTarget] = useState<string>(accounts.length ? '' : NEW_ACCOUNT);
  const [newName, setNewName] = useState('');
  const [personal, setPersonal] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [result, setResult] = useState<ImportResult | null>(null);

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!file) return;
    setBusy(true);
    setError('');
    const form = new FormData();
    form.append('file', file);
    if (target && target !== NEW_ACCOUNT) form.append('account_id', target);
    if (target === NEW_ACCOUNT && newName.trim()) form.append('new_account_name', newName.trim());
    if (personal) form.append('personal', 'true');
    try {
      const resp = await fetch(`${getApiBase()}/transactions/import`, {
        method: 'POST',
        credentials: 'include',
        body: form,
      });
      const body = await resp.json().catch(() => ({}));
      if (!resp.ok) {
        setError(typeof body.detail === 'string' ? body.detail : 'The file could not be imported.');
        return;
      }
      setResult(body as ImportResult);
      await onImported();
    } catch (err) {
      setError(`Network error: ${err}`);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4 bg-[#1A1714]/40 backdrop-blur-[2px]">
      <div className="cream-panel p-6 max-w-md w-full relative bg-[#FFFFFF]">
        <div className="flex items-center gap-2 mb-4">
          <Upload className="w-4 h-4 text-[#8F7848]" strokeWidth={1.6} />
          <h3 className="text-base font-semibold text-[#1A1714] font-heading">Import bank statement</h3>
        </div>

        {error && (
          <div className="p-3 mb-4 bg-[#FAF4F2] border border-[#E8D4CE] text-xs text-[#8C4A3A] flex items-start gap-2">
            <AlertCircle className="w-4 h-4 mt-0.5 flex-shrink-0" strokeWidth={1.6} />
            <p>{error}</p>
          </div>
        )}

        {result ? (
          <div className="space-y-3">
            <div className="py-3 text-center space-y-1.5">
              <CheckCircle2 className="w-8 h-8 text-[#3D6B54] mx-auto" strokeWidth={1.5} />
              <h4 className="text-sm font-semibold text-[#1A1714] font-heading">
                {result.new_transactions} new booking{result.new_transactions === 1 ? '' : 's'} in {result.account_name}
              </h4>
              <p className="text-xs text-[#6B645A]">
                {result.source} · {result.first_date ?? '–'} to {result.last_date ?? '–'} · {result.duplicates} already imported
                {result.skipped ? ` · ${result.skipped} skipped` : ''}
              </p>
            </div>
            {result.warnings.length > 0 && (
              <ul className="text-[11px] text-[#6B645A] bg-[#F3F0EA] border border-[#E5DFD4] p-3 space-y-1 list-disc list-inside">
                {result.warnings.map((w) => (
                  <li key={w}>{w}</li>
                ))}
              </ul>
            )}
            <div className="flex justify-end">
              <button type="button" onClick={onClose} className="gold-button-primary text-xs px-4 py-2">
                Done
              </button>
            </div>
          </div>
        ) : (
          <form onSubmit={submit} className="space-y-4">
            <p className="text-xs text-[#6B645A]">
              CSV exports from N26, DKB, ING, comdirect, Revolut, PayPal, American Express and most other banks, or
              CAMT.053 files (.xml or .zip). Importing the same file again adds nothing twice.
            </p>
            <div>
              <label className="text-xs text-[#6B645A] font-medium block mb-1">File</label>
              <input
                type="file"
                accept=".csv,.txt,.xml,.zip"
                onChange={(e) => setFile(e.target.files?.[0] ?? null)}
                className="text-xs w-full"
                required
              />
            </div>
            <div>
              <label className="text-xs text-[#6B645A] font-medium block mb-1">Account</label>
              <select value={target} onChange={(e) => setTarget(e.target.value)} className="cream-input text-xs px-3 py-2 w-full">
                <option value="">Match by the IBAN in the file</option>
                {accounts.map((acc) => (
                  <option key={acc.id} value={acc.id}>
                    {acc.name}
                    {acc.iban ? ` (…${acc.iban.slice(-4)})` : ''}
                  </option>
                ))}
                <option value={NEW_ACCOUNT}>New account…</option>
              </select>
            </div>
            {target === NEW_ACCOUNT && (
              <div className="space-y-2">
                <input
                  type="text"
                  value={newName}
                  onChange={(e) => setNewName(e.target.value)}
                  className="cream-input text-xs px-3 py-2 w-full"
                  placeholder="e.g. N26, Amex, PayPal"
                  required
                />
                <label className="flex items-center gap-2 text-xs text-[#6B645A]">
                  <input type="checkbox" checked={personal} onChange={(e) => setPersonal(e.target.checked)} />
                  Personal account (not in household totals)
                </label>
              </div>
            )}
            <div className="flex items-center justify-end gap-2 pt-2">
              <button type="button" onClick={onClose} className="cream-button text-xs font-medium px-4 py-2">
                Cancel
              </button>
              <button
                type="submit"
                disabled={busy || !file}
                className="gold-button-primary text-xs px-4 py-2 flex items-center gap-1.5 disabled:opacity-50"
              >
                {busy ? (
                  <>
                    <Loader2 className="w-3.5 h-3.5 animate-spin" /> Importing…
                  </>
                ) : (
                  'Import'
                )}
              </button>
            </div>
          </form>
        )}
      </div>
    </div>
  );
};
