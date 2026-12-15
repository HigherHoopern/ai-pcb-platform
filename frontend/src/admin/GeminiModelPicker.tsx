import { useEffect, useRef, useState } from 'react';
import { apiFetch } from '@/lib/apiClient';
import type { GeminiModelOption } from '@/types/api';
import { modelInputClass, modelLabelClass, modelSelectClass } from './TierModelCard';

interface Props {
  model: string;
  onChange: (model: string) => void;
  presets: GeminiModelOption[];
  baseUrl: string;
  apiKey: string;
  useGeminiApi: boolean;
}

export function GeminiModelPicker({ model, onChange, presets, baseUrl, apiKey, useGeminiApi }: Props) {
  const [manual, setManual] = useState(false);
  const [catalog, setCatalog] = useState<GeminiModelOption[] | null>(null);
  const [loading, setLoading] = useState(false);
  const [message, setMessage] = useState('');
  const request = useRef<AbortController | null>(null);

  useEffect(() => {
    setCatalog(null);
    setMessage('');
    setLoading(false);
    return () => request.current?.abort();
  }, [baseUrl, apiKey, useGeminiApi]);

  async function loadModels(form: HTMLFormElement) {
    request.current?.abort();
    const controller = new AbortController();
    request.current = controller;
    setLoading(true);
    setMessage('');
    const fields = new FormData(form);
    try {
      const result = await apiFetch<{ success: boolean; models?: GeminiModelOption[]; error?: string }>(
        '/api/admin/tier_models/custom/gemini_models', {
          method: 'POST', signal: controller.signal,
          body: JSON.stringify({ base_url: fields.get('base_url'), api_key: fields.get('api_key') }),
        });
      if (controller.signal.aborted) return;
      if (!result.success) throw new Error(result.error || '读取模型列表失败');
      const models = result.models || [];
      setCatalog(models);
      setMessage(models.length ? `此接口返回了 ${models.length} 个文本生成模型。` : '此接口没有返回文本生成模型。');
    } catch (error) {
      if (!controller.signal.aborted) setMessage(error instanceof Error ? error.message : '读取模型列表失败');
    } finally {
      if (!controller.signal.aborted) setLoading(false);
    }
  }

  const options = catalog ?? presets;
  const hasCurrent = options.some(item => item.id === model);
  return (
    <div className="sm:col-span-2 space-y-1">
      <div className="flex items-center justify-between gap-2">
        <label htmlFor="tm-custom-gemini" className={modelLabelClass}>模型名称 (Model ID)</label>
        {useGeminiApi && (
          <button type="button" disabled={loading} className="text-[11px] text-[var(--brand-primary)] cursor-pointer disabled:opacity-60"
            onClick={e => { if (e.currentTarget.form) void loadModels(e.currentTarget.form); }}>
            {loading ? '读取中…' : '读取可用模型'}
          </button>
        )}
      </div>
      <select id="tm-custom-gemini" name={manual ? undefined : 'model_name'} required
        className={modelSelectClass + ' user-invalid:border-rose-500'} value={manual ? '__manual__' : model}
        onChange={e => {
          const value = e.target.value;
          setManual(value === '__manual__');
          if (value !== '__manual__') onChange(value);
        }}>
        <option value="" disabled>请选择模型</option>
        {model && !hasCurrent && <option value={model}>当前模型 · {model}</option>}
        <optgroup label={catalog === null ? 'Gemini 预设' : '接口返回的模型'}>
          {options.map(item => <option key={item.id} value={item.id}>{item.label}</option>)}
        </optgroup>
        <option value="__manual__">手动输入模型 ID</option>
      </select>
      {manual && (
        <>
          <label htmlFor="tm-custom-model" className={modelLabelClass}>自定义模型 ID</label>
          <input id="tm-custom-model" name="model_name" required maxLength={160} className={modelInputClass}
            spellCheck={false} autoComplete="off" placeholder="例如 gemini-4-neon"
            value={model} onChange={e => onChange(e.target.value)} />
        </>
      )}
      <p role="status" className="text-[11px] text-[var(--ink-muted)] empty:sr-only">{message}</p>
    </div>
  );
}
