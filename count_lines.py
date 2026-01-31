import os

# Directories to ignore
IGNORE_DIRS = {
    '__pycache__', '.lh', 'cache', 'instance', 'logs', 'migrations', 'venv'
}

# File extensions to ignore
IGNORE_EXTENSIONS = {'.db', '.json', '.csv', '.txt'}

# File extensions to count
COUNT_EXTENSIONS = {'.py', '.js', '.html', '.css'}

def count_lines_in_file(file_path):
    with open(file_path, 'r', encoding='utf-8') as file:
        return sum(1 for line in file if line.strip())

def count_lines_in_directory(directory):
    total_lines = 0
    for root, dirs, files in os.walk(directory):
        # Remove ignored directories
        dirs[:] = [d for d in dirs if d not in IGNORE_DIRS]
        
        for file in files:
            file_extension = os.path.splitext(file)[1]
            if file_extension in COUNT_EXTENSIONS and file_extension not in IGNORE_EXTENSIONS:
                file_path = os.path.join(root, file)
                total_lines += count_lines_in_file(file_path)
    return total_lines

if __name__ == "__main__":
    directory = "."  # Current directory, change this if needed
    total_lines = count_lines_in_directory(directory)
    print(f"Total lines of code: {total_lines}")