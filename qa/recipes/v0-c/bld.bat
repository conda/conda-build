@echo on
rem The import library is zlib.lib in most builds and z.lib in some.
set "ZLIB=zlib.lib"
if not exist "%LIBRARY_LIB%\zlib.lib" set "ZLIB=z.lib"
if not exist "%LIBRARY_BIN%" mkdir "%LIBRARY_BIN%"
cl.exe /nologo /MD /I"%LIBRARY_INC%" hello.c /Fe:"%LIBRARY_BIN%\qa-hello.exe" /link /LIBPATH:"%LIBRARY_LIB%" %ZLIB%
if errorlevel 1 exit 1
