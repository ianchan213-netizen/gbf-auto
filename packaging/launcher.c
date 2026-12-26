/* Portable x64 GUI launcher. Uses the private Python runtime in this directory.
   Build with zig cc -target x86_64-windows-gnu -municode -Wl,--subsystem,windows -Os
   -o RaidDesk.exe packaging/launcher.c -luser32 */
#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wchar.h>
#include <stdio.h>

static wchar_t base[32768], python[32768], tcl[32768], tk[32768];
static wchar_t command[32768];

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE prev, LPWSTR cmd, int show) {
    DWORD n=GetModuleFileNameW(NULL,base,32768);
    if (!n || n>16000) return 2;
    wchar_t *slash=wcsrchr(base,L'\\');
    if (!slash) return 2;
    *slash=L'\0';
    const wchar_t *required[] = {
        L"python\\pythonw.exe", L"app\\raid_desk.py", L"app\\cdp_engine\\page.js",
        L"app\\cdp_engine\\targets.js", L"app\\cdp_engine\\verification.json"
    };
    for (size_t i=0; i<sizeof(required)/sizeof(*required); i++) {
        swprintf(command,32768,L"%ls\\%ls",base,required[i]);
        DWORD attr=GetFileAttributesW(command);
        if (attr==INVALID_FILE_ATTRIBUTES || (attr & FILE_ATTRIBUTE_DIRECTORY)) {
            swprintf(command,32768,L"Missing %ls. Extract the complete ZIP into a new folder.",required[i]);
            MessageBoxW(NULL,command,L"Raid Desk",MB_OK|MB_ICONERROR);
            return 1;
        }
    }
    swprintf(python,32768,L"%ls\\python\\pythonw.exe",base);
    swprintf(tcl,32768,L"%ls\\python\\tcl\\tcl8.6",base);
    swprintf(tk,32768,L"%ls\\python\\tcl\\tk8.6",base);
    SetEnvironmentVariableW(L"TCL_LIBRARY",tcl);
    SetEnvironmentVariableW(L"TK_LIBRARY",tk);
    swprintf(command,32768,L"\"%ls\" -E -s -B -X utf8 \"%ls\\app\\raid_desk.py\"",python,base);
    STARTUPINFOW si={0};
    PROCESS_INFORMATION pi={0};
    si.cb=sizeof(si);
    if (!CreateProcessW(python,command,NULL,NULL,FALSE,0,NULL,base,&si,&pi)) {
        MessageBoxW(NULL,L"Extract the complete ZIP to a local folder. Keep python and app next to RaidDesk.exe.",L"Raid Desk",MB_OK|MB_ICONERROR);
        return 1;
    }
    CloseHandle(pi.hThread);
    WaitForSingleObject(pi.hProcess,INFINITE);
    DWORD rc=1;
    GetExitCodeProcess(pi.hProcess,&rc);
    CloseHandle(pi.hProcess);
    if (rc!=0) {
        MessageBoxW(NULL,L"Raid Desk stopped unexpectedly. Run Check.bat for local diagnostics.",L"Raid Desk",MB_OK|MB_ICONERROR);
    }
    return (int)rc;
}
