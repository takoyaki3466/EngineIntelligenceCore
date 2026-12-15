// EIC error exporter (Unity Editor only). Put this file under any Editor/ folder.
// Appends compile errors and runtime errors/exceptions/asserts/warnings to
// <project>/.eic/errors.jsonl (one JSON object per line) for `eic errors --dedup`.
// On each recompile / Play (and past 5 MB) it is moved to errors.jsonl.1 (EIC reads both;
// the current file alone is the error count used for the convergence metric).
// The file is only written when <project>/.eic/ exists (i.e. after `eic init`).
// Not verified inside the Unity Editor by the EIC test suite.
#if UNITY_EDITOR
using System;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.Compilation;
using UnityEngine;

namespace Eic.Editor
{
    [InitializeOnLoad]
    public static class EicErrorExporter
    {
        const int MaxFileBytes = 5 * 1024 * 1024;
        static readonly object Gate = new object();
        static readonly string EicDir =
            Path.Combine(Directory.GetParent(Application.dataPath).FullName, ".eic");
        static readonly string OutPath = Path.Combine(EicDir, "errors.jsonl");

        static EicErrorExporter()
        {
            Application.logMessageReceivedThreaded -= OnLog;
            Application.logMessageReceivedThreaded += OnLog;
            CompilationPipeline.assemblyCompilationFinished -= OnCompiled;
            CompilationPipeline.assemblyCompilationFinished += OnCompiled;
            CompilationPipeline.compilationStarted -= OnCompileStart;
            CompilationPipeline.compilationStarted += OnCompileStart;
            EditorApplication.playModeStateChanged -= OnPlayMode;
            EditorApplication.playModeStateChanged += OnPlayMode;
        }

        // Like "Clear on Play / Recompile" in the Console: the current log starts empty and the
        // previous one becomes errors.jsonl.1 (EIC still reads it as history).
        static void OnCompileStart(object _) { Rotate(); }

        static void OnPlayMode(PlayModeStateChange change)
        {
            if (change == PlayModeStateChange.ExitingEditMode) Rotate();
        }

        static void Rotate()
        {
            try
            {
                lock (Gate)
                {
                    if (File.Exists(OutPath)) File.Copy(OutPath, OutPath + ".1", true);
                    if (File.Exists(OutPath)) File.Delete(OutPath);
                }
            }
            catch (Exception)
            {
                // keep logging even if the rotation failed
            }
        }

        static void OnLog(string condition, string stackTrace, LogType type)
        {
            if (type == LogType.Log) return;
            // compile errors arrive from OnCompiled; the Console echo would form a second group
            if (type == LogType.Error && condition != null && condition.Contains(": error CS")) return;
            Write(type.ToString(), condition, stackTrace, "", 0);
        }

        static void OnCompiled(string assembly, CompilerMessage[] messages)
        {
            foreach (var m in messages)
            {
                if (m.type != CompilerMessageType.Error) continue;
                Write("compile", m.message, "", m.file, m.line);
            }
        }

        static void Write(string kind, string message, string stack, string file, int line)
        {
            if (!Directory.Exists(EicDir)) return;
            kind = kind ?? ""; message = message ?? ""; stack = stack ?? ""; file = file ?? "";
            var sb = new StringBuilder(256);
            sb.Append("{\"time\":").Append(Quote(DateTime.UtcNow.ToString("o")));
            sb.Append(",\"kind\":").Append(Quote(kind));
            sb.Append(",\"message\":").Append(Quote(message));
            sb.Append(",\"stack\":").Append(Quote(stack));
            sb.Append(",\"file\":").Append(Quote(file.Replace('\\', '/')));
            sb.Append(",\"line\":").Append(line).Append("}\n");
            try
            {
                lock (Gate)
                {
                    var info = new FileInfo(OutPath);
                    if (info.Exists && info.Length > MaxFileBytes)
                        File.Move(OutPath, OutPath + ".1", true);
                    File.AppendAllText(OutPath, sb.ToString(), new UTF8Encoding(false));
                }
            }
            catch (Exception)
            {
                // never throw from a log callback (it would log again); drop this entry instead
            }
        }

        static string Quote(string s)
        {
            s = s ?? "";
            var sb = new StringBuilder(s.Length + 2).Append('"');
            foreach (var c in s)
            {
                switch (c)
                {
                    case '"': sb.Append("\\\""); break;
                    case '\\': sb.Append("\\\\"); break;
                    case '\n': sb.Append("\\n"); break;
                    case '\r': sb.Append("\\r"); break;
                    case '\t': sb.Append("\\t"); break;
                    default:
                        if (c < 0x20) sb.Append("\\u").Append(((int)c).ToString("x4"));
                        else sb.Append(c);
                        break;
                }
            }
            return sb.Append('"').ToString();
        }
    }
}
#endif
